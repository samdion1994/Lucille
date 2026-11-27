"""WITH DEBUGGING MODE: D lines are code, parsed, gated and compiled like any other line."""

from lucille.mock.debugging_lines import (
    activate_debugging_lines,
    declares_debugging_mode,
)
from lucille.mock.engine.checks import run_static_checks

# Issue #274: under SOURCE-COMPUTER ... WITH DEBUGGING MODE the D lines
# are code -- parsed, gated and compiled like any other line.

PROGRAM = """       IDENTIFICATION DIVISION.
       PROGRAM-ID. DBG.
       ENVIRONMENT DIVISION.
       CONFIGURATION SECTION.
       SOURCE-COMPUTER. IBM-370 WITH DEBUGGING MODE.
       DATA DIVISION.
       WORKING-STORAGE SECTION.
       01  WS-A    PIC 9(3) VALUE 0.
       01  WS-TRC  PIC 9(3) VALUE 0.
       PROCEDURE DIVISION.
       0000-MAIN.
           ADD 1 TO WS-A
      D    ADD 1 TO WS-TRC
           GOBACK.
"""


def _fixed(*lines: str) -> str:
    """Code lines start in column 8; a line starting `D` or `*` has it in
    column 7."""
    return "".join(
        f"      {line}\n" if line[:1] in ("D", "*") else f"       {line}\n"
        for line in lines
    )


def test_d_lines_become_code_only_under_debugging_mode_issue_274():
    active = activate_debugging_lines(PROGRAM)
    assert "           ADD 1 TO WS-TRC" in active.splitlines()
    plain = PROGRAM.replace(" WITH DEBUGGING MODE", "")
    assert activate_debugging_lines(plain) == plain
    commented = PROGRAM.replace(
        "       SOURCE-COMPUTER. IBM-370 WITH DEBUGGING MODE.",
        "      *SOURCE-COMPUTER. IBM-370 WITH DEBUGGING MODE.",
    )
    assert not declares_debugging_mode(commented)


def test_a_boundary_on_a_d_line_must_be_mocked_issue_274(tmp_path):
    program = tmp_path / "DBG.cbl"
    program.write_text(
        PROGRAM.replace(
            "      D    ADD 1 TO WS-TRC", '      D    CALL "TRACER" USING WS-TRC'
        )
    )
    cut = tmp_path / "DBG.cut"
    cut.write_text(
        'TESTSUITE "dbg"\nTESTCASE "adds"\n    PERFORM 0000-MAIN\n'
        "    EXPECT WS-A TO BE 1\n"
    )
    problems = run_static_checks(program, cut, None).problems
    assert any("UNMOCKED_CALL" in p and "TRACER" in p for p in problems), problems


def test_issue_497_only_the_source_computer_paragraph_counts():
    from lucille.mock.debugging_lines import declares_debugging_mode

    literal = _fixed(
        "IDENTIFICATION DIVISION.",
        "PROGRAM-ID. DBGL.",
        "PROCEDURE DIVISION.",
        "    DISPLAY 'RECOMPILE WITH DEBUGGING MODE FOR TRACES'",
        "D    DISPLAY 'WITH DEBUGGING MODE'",
        "    GOBACK.",
    )
    assert not declares_debugging_mode(literal)
    split = _fixed(
        "IDENTIFICATION DIVISION.",
        "PROGRAM-ID. DBGL2.",
        "ENVIRONMENT DIVISION.",
        "CONFIGURATION SECTION.",
        "SOURCE-COMPUTER. IBM-370 WITH",
        "    DEBUGGING MODE.",
        "OBJECT-COMPUTER. IBM-370.",
    )
    assert declares_debugging_mode(split)
    no_with = _fixed("SOURCE-COMPUTER. IBM-370 DEBUGGING MODE.")
    assert declares_debugging_mode(no_with)
    elsewhere = _fixed(
        "SOURCE-COMPUTER. IBM-370.",
        "OBJECT-COMPUTER. IBM-370.",
        "*SOURCE-COMPUTER. IBM-370 WITH DEBUGGING MODE.",
    )
    assert not declares_debugging_mode(elsewhere)
    in_sequence_area = (
        "       SOURCE-COMPUTER. IBM-370." + " " * 40 + "DEBUGGING MODE\n"
    )
    assert not declares_debugging_mode(in_sequence_area)
