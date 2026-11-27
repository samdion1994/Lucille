"""`PROGRAM-ID. NAME` with no closing period (2026-11-16 batch: three
programs refused with "the AST is missing content", although lucille cobol
had only tolerated the missing period). IBM compiles it; GnuCOBOL does not,
so lucille mock adds the period to the copy it splices."""

from pathlib import Path

import pytest

from lucille.mock.analysis.refusal import check_whole_program
from lucille.mock.engine.checks import run_static_checks
from lucille.mock.splicer.headers import terminate_program_id
from tests.cobol._builders import FAIL_FAST, parse

SOURCE = """\
       IDENTIFICATION DIVISION.
       PROGRAM-ID. NOPERIOD
       AUTHOR. X.
       DATA DIVISION.
       WORKING-STORAGE SECTION.
       01  WS-A PIC 9 VALUE 0.
       PROCEDURE DIVISION.
       MAIN-PARA.
           ADD 1 TO WS-A
           GOBACK.
"""

CUT = """\
TESTSUITE "NOPERIOD"
TESTCASE "adds one"
  PERFORM MAIN-PARA
  EXPECT WS-A TO BE 1
"""


@pytest.mark.parametrize(
    ("lines", "expected"),
    [
        (["PROGRAM-ID. A", "AUTHOR. X."], ["PROGRAM-ID. A.", "AUTHOR. X."]),
        (
            ["PROGRAM-ID.", "  A", "DATA DIVISION."],
            ["PROGRAM-ID.", "  A.", "DATA DIVISION."],
        ),
        (["PROGRAM-ID. A IS INITIAL  *> x"], ["PROGRAM-ID. A IS INITIAL.  *> x"]),
        (["PROGRAM-ID. 'A'", "DATA DIVISION."], ["PROGRAM-ID. 'A'.", "DATA DIVISION."]),
    ],
)
def test_the_period_goes_after_the_name(lines, expected):
    assert terminate_program_id(lines) == expected


@pytest.mark.parametrize(
    "lines",
    [
        ["PROGRAM-ID. A.", "AUTHOR. X."],
        ["PROGRAM-ID. A", "  IS INITIAL.", "DATA DIVISION."],
        ["PROGRAM-ID. A AUTHOR. X."],
        ["DATA DIVISION."],
    ],
)
def test_other_layouts_are_left_alone(lines):
    assert terminate_program_id(lines) == lines


def test_the_tolerated_warning_no_longer_refuses():
    result = parse(SOURCE, recovery=FAIL_FAST, filename="NOPERIOD.cbl")
    assert any("Missing '.' after program name" in str(w) for w in result.warnings)
    assert check_whole_program(result) == []


def test_run_static_checks_splices_a_copy_with_the_period(tmp_path: Path):
    source = tmp_path / "NOPERIOD.cbl"
    source.write_text(SOURCE, encoding="utf-8")
    cut = tmp_path / "NOPERIOD.cut"
    cut.write_text(CUT, encoding="utf-8")
    checked = run_static_checks(source, cut, None)
    assert checked.problems == []
    assert checked.lines is not None
    assert any(line.split() == ["PROGRAM-ID.", "NOPERIOD."] for line in checked.lines)
