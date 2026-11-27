"""COBOL source is split into records on `\\n` / `\\r\\n` / `\\r` only.

lucille.cobol numbers a source's records that way (`SourceLocation.line`), but
lucille mock split the same text with `str.splitlines()`, which also breaks on
form feed, vertical tab, `\\x1c`-`\\x1e`, NEL and U+2028/2029. A legacy
source carrying a page-eject form feed inside a comment line therefore had
one more line in lucille mock's `lines` than in the parser's view, and every
splice after it landed one line early: `lucille mock run` commented out the
statement BEFORE a mocked CALL, spliced the mock dispatch there, and left
the real `CALL "SUB"` in place to execute (reproduced against the
lucille-cobc container: `libcob: error: module 'SUB' not found`).
"""

import pytest

from lucille.core.lines import split_source_lines
from lucille.mock._literals import split_long_move
from lucille.mock.analysis.refusal import (
    REFUSAL_EXPLANATIONS,
    check_mock_body_line_length,
)
from lucille.mock.cli.main import main
from lucille.mock.engine.checks import run_static_checks
from lucille.mock.model import HookStep
from lucille.mock.splicer.driver import _step_lines
from lucille.mock.splicer.injector import build_rows_block

SOURCE = (
    "       IDENTIFICATION DIVISION.\n"
    "       PROGRAM-ID. FFPROG.\n"
    "       DATA DIVISION.\n"
    "       WORKING-STORAGE SECTION.\n"
    "      * SECTION BREAK {sep} PAGE 2\n"
    '       01 WS-A PIC X(5) VALUE "HELLO".\n'
    "       01 WS-R PIC 9(3) VALUE 0.\n"
    "       PROCEDURE DIVISION.\n"
    "       MAIN-PARA.\n"
    "           MOVE 1 TO WS-R\n"
    '           CALL "SUB" USING WS-A\n'
    "           MOVE 2 TO WS-R\n"
    "           GOBACK.\n"
)

CUT = (
    'TESTSUITE "FF"\n'
    'TESTCASE "calls sub"\n'
    '    MOCK CALL "SUB"\n'
    "        MOVE 0 TO RETURN-CODE\n"
    "    END-MOCK\n"
    "    PERFORM MAIN-PARA\n"
    "    EXPECT WS-R TO BE 2\n"
)

# Every character str.splitlines() treats as a line boundary that is not a
# record delimiter.
NON_RECORD_BREAKS = ["\x0b", "\x0c", "\x1c", "\x1d", "\x1e", "\x85", " "]


@pytest.mark.parametrize("sep", NON_RECORD_BREAKS)
def test_split_source_lines_keeps_non_record_breaks_inside_the_line(sep):
    assert split_source_lines(f"a{sep}b\nc") == [f"a{sep}b", "c"]


def test_split_source_lines_mirrors_splitlines_on_real_record_breaks():
    for text in ["", "a", "a\n", "a\nb", "a\r\nb\r\n", "a\rb", "a\n\nb\n"]:
        assert split_source_lines(text) == text.splitlines()


@pytest.mark.parametrize("sep", NON_RECORD_BREAKS)
def test_boundary_site_line_indexes_the_mocked_statement(tmp_path, sep):
    program = tmp_path / "FFPROG.cbl"
    program.write_text(SOURCE.format(sep=sep), encoding="utf-8")
    cut = tmp_path / "FFPROG.cut"
    cut.write_text(CUT, encoding="utf-8")

    checked = run_static_checks(program, cut, None)
    assert checked.ok, checked.problems
    [site] = [s for s in checked.surface.boundary_sites if s.label == "CALL"]
    # The splicer comments out lines[site.line - 1 ...]: it must be the CALL.
    assert 'CALL "SUB"' in checked.lines[site.line - 1]


def test_mutate_list_reports_original_line_numbers(tmp_path, capsys):
    program = tmp_path / "FFPROG.cbl"
    program.write_text(SOURCE.format(sep="\x0c"), encoding="utf-8")
    cut = tmp_path / "FFPROG.cut"
    cut.write_text(CUT, encoding="utf-8")

    assert main(["mutate", str(program), "--cut", str(cut), "--list"]) == 0
    out = capsys.readouterr().out
    # MOVE 1 is on record 10 and MOVE 2 on record 12 -- not 11 and 13.
    assert "line 10 [move-literal] MOVE 1 -> MOVE 2" in out
    assert "line 12 [move-literal] MOVE 2 -> MOVE 3" in out


# Regression: bug hunt of 2026-11-05 on the .cut suite language and the CLI
# (executed counterpart:
# tests/integration/test_cut_suite_language.py). `.cut` text was
# split with `str.splitlines()`: a form feed (or VT, NEL, U+2028) inside a `*>`
# comment cut the comment in two, and every later line number was one off in
# lint, stub scanning and the --record-expectations rewrite.
from lucille.mock.dsl.parser import parse_cut
from lucille.mock.dsl.stub_expectations import scan_stub_expectations
from lucille.mock.project.discovery import read_program_line

# --- 2. form feed inside .cut text ------------------------------------------

FF_CUT = (
    'TESTSUITE "ff"\n'
    "*> page\x0c eject and a line separator\n"
    'TESTCASE "a"\n'
    "    PERFORM MAIN-PARA\n"
    "    *> STUB EXPECT WS-B\n"
    "    EXPECT WS-B TO BE 1\n"
)


def test_a_form_feed_in_a_comment_neither_splits_it_nor_shifts_lines():
    suite = parse_cut(FF_CUT)
    case = suite.test_cases[0]
    assert case.line == 3
    assert case.expectations[0].line == 6


def test_stub_scan_and_program_directive_count_lines_the_same_way(tmp_path):
    stubs = scan_stub_expectations(FF_CUT, parse_cut(FF_CUT))
    assert [stub.line for stub in stubs.stubs] == [5]
    cut = tmp_path / "ff.cut"
    cut.write_text('*> \x0c PROGRAM "WRONG.cbl"\nTESTSUITE "s"\nPROGRAM "P.cbl"\n')
    assert read_program_line(cut) == "P.cbl"


# Issue #322: cobc -free truncates a source line past 512 bytes. Long
# literals in hook MOVEs, ROWS / TERMINAL values and mock body MOVEs were
# written on one driver line (only TESTCASE setup MOVEs and EXPECTs were
# split), so a lint-clean suite failed to compile. They are now split into
# `&` pieces; a mock body line that still cannot fit is refused.

LIT = 'X"' + "41" * 300 + '"'


def _fits(lines: list[str]) -> bool:
    return all(len(line) <= 512 for line in lines)


def _rejoined(lines: list[str]) -> str:
    return " ".join(line.strip() for line in lines)


def test_split_long_move_splits_only_a_whole_long_literal_issue_322():
    lines = split_long_move(f"        MOVE {LIT} TO WS-BUF")
    assert len(lines) > 1 and _fits(lines)
    assert lines[0].startswith('        MOVE X"4141')
    assert lines[1].lstrip().startswith('& X"41')
    assert lines[-1].endswith('" TO WS-BUF')
    for line in ("MOVE 1 TO WS-N", 'MOVE "A TO B" TO WS-X', "ADD 1 TO WS-N"):
        assert split_long_move(line) == [line]


def test_hook_move_steps_are_split_issue_322():
    step = HookStep(kind="MOVE", target="WS-HOLD", value=LIT, line=1)
    lines = _step_lines([step])
    assert len(lines) > 1 and _fits(lines)
    assert _rejoined(lines).startswith("MOVE X")
    assert _rejoined(lines).endswith("TO WS-HOLD")


def test_rows_and_terminal_values_are_split_issue_322():
    lines = build_rows_block(
        "UT-T",
        [[("IN-REC", LIT)]],
        row_suffix_moves=[],
        exhausted_moves=[f"MOVE {LIT} TO IN-REC"],
    )
    assert _fits(lines)
    assert sum(line.lstrip().startswith("MOVE X") for line in lines) == 2


def test_a_body_line_that_cannot_be_split_is_refused_issue_322():
    long_name = "WS-" + "A" * 26
    expression = " + ".join([long_name] * 20)
    suite = parse_cut(
        'TESTSUITE "S"\n'
        'TESTCASE "c"\n'
        '    MOCK CALL "SUB"\n'
        f"        COMPUTE WS-N = {expression}\n"
        f"        MOVE {LIT} TO WS-BUF\n"
        "    END-MOCK\n"
        "    PERFORM P\n"
    )
    reasons = check_mock_body_line_length(suite)
    assert [r.code for r in reasons] == ["MOCK_LINE_TOO_LONG"]
    assert 'MOCK CALL "SUB"' in reasons[0].message
    assert "COMPUTE" in reasons[0].message
    assert "MOCK_LINE_TOO_LONG" in REFUSAL_EXPLANATIONS
