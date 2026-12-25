"""Names declared more than once, read through `OF`/`IN` qualification:
their PICTURE (reports, `--record-expectations`) and whether an EXPECT on
one compares by de-edited value."""

from __future__ import annotations

import pytest

from lucille.mock._qualified import qualified_lookup, qualified_member
from lucille.mock.dsl.parser import CutParseError
from lucille.mock.dsl.pictures import field_pictures, numeric_edited_fields, picture_for
from lucille.mock.dsl.stub_expectations import scan_stub_expectations
from lucille.mock.model import ExpectDirective, MockTestCase, MockTestSuite
from lucille.mock.report.results import _RECORD_RE
from lucille.mock.splicer.driver import build_driver
from lucille.mock.splicer.naming import TallyRegistry
from tests.cobol._builders import FAIL_FAST, parse

PROGRAM = """\
       IDENTIFICATION DIVISION.
       PROGRAM-ID. P.
       DATA DIVISION.
       WORKING-STORAGE SECTION.
       01  IN-REC.
           05  AMT        PIC S9(5)V99.
           05  RATE       PIC 9(3).
           05  BAL-ED     PIC ZZ9.99.
       01  OUT-REC.
           05  AMT        PIC S9(5)V99 COMP-3.
           05  DETAIL.
               10  RATE   PIC 9V99.
           05  BAL-ED     PIC 9(3)V99.
       PROCEDURE DIVISION.
           STOP RUN.
"""


def _pictures() -> dict[str, str]:
    return field_pictures(parse(PROGRAM, recovery=FAIL_FAST).ast)


def test_a_name_declared_twice_with_one_picture_keeps_its_plain_key() -> None:
    pictures = _pictures()
    assert pictures["AMT"] == "S9(5)V99"
    assert picture_for("AMT OF OUT-REC", pictures) == "S9(5)V99"


def test_differing_pictures_resolve_through_the_qualifier() -> None:
    pictures = _pictures()
    assert "RATE" not in pictures
    assert picture_for("RATE", pictures) is None
    assert picture_for("RATE OF IN-REC", pictures) == "9(3)"
    # Qualification may skip a level, and IN means OF.
    assert picture_for("RATE OF OUT-REC", pictures) == "9V99"
    assert picture_for("RATE IN DETAIL IN OUT-REC", pictures) == "9V99"
    assert picture_for("rate of detail(2)", pictures) == "9V99"
    # Qualifiers in the wrong order, or naming no ancestor, settle nothing.
    assert picture_for("RATE OF OUT-REC OF DETAIL", pictures) is None
    assert picture_for("RATE OF NO-SUCH", pictures) is None


def test_numeric_edited_follows_the_qualified_declaration() -> None:
    edited = numeric_edited_fields(parse(PROGRAM, recovery=FAIL_FAST).ast)
    assert qualified_member("BAL-ED OF IN-REC", edited)
    assert not qualified_member("BAL-ED OF OUT-REC", edited)
    assert not qualified_member("BAL-ED", edited)


def test_qualified_lookup_plain_and_dotted_keys() -> None:
    entries = {"A": "1", "G1.B": "2", "G2.B": "3", "TOP.G3.C": "4"}
    assert qualified_lookup("A", entries) == "1"
    assert qualified_lookup("B", entries) is None
    assert qualified_lookup("B OF G2", entries) == "3"
    assert qualified_lookup("C OF TOP", entries) == "4"
    assert qualified_lookup("C IN G3 IN TOP", entries) == "4"
    assert qualified_lookup("", entries) is None


def _build(*expectations, numeric_edited) -> str:
    case = MockTestCase(
        name="c",
        mocks=[],
        setup_moves=[],
        perform_target="MAIN-PARA",
        expectations=list(expectations),
        verifications=[],
    )
    suite = MockTestSuite(name="s", test_cases=[case])
    artifact = build_driver(
        suite,
        reset_lines=[],
        registry=TallyRegistry(suite),
        numeric_edited=numeric_edited,
    )
    return "\n".join(artifact.working_storage_lines + artifact.procedure_lines)


def test_qualified_numeric_edited_expect_compares_by_value() -> None:
    code = _build(
        ExpectDirective("BAL-ED OF IN-REC", "1.50"),
        numeric_edited={"IN-REC.BAL-ED"},
    )
    assert "COMPUTE UT-DEEDIT-VALUE = FUNCTION NUMVAL-C(BAL-ED OF IN-REC)" in code
    assert "IF UT-DEEDIT-VALUE NOT = 1.50" in code


def test_combined_condition_on_a_numeric_edited_field_compares_by_value() -> None:
    """`TO BE GREATER THAN 0 AND LESS THAN 10` compared `"  5"` with 0 as
    text, and failed, where the single-relation form passed."""
    code = _build(
        ExpectDirective("WS-ED", "0 AND LESS THAN 10", operator=">"),
        ExpectDirective("WS-ED", "7 OR 8", operator="NOT ="),
        numeric_edited={"WS-ED"},
    )
    assert "01  UT-DEEDIT-VALUE" in code
    assert code.count("COMPUTE UT-DEEDIT-VALUE = FUNCTION NUMVAL-C(WS-ED)") == 2
    assert "IF NOT (UT-DEEDIT-VALUE > 0 AND LESS THAN 10)" in code
    assert "IF (UT-DEEDIT-VALUE = 7 OR 8)" in code


def test_combined_condition_with_a_text_operand_stays_textual() -> None:
    code = _build(
        ExpectDirective("WS-ED", '"  5" OR "  6"'),
        ExpectDirective("WS-ED(1:2)", "0 OR 1"),
        ExpectDirective("WS-NUM", "0 OR 1"),
        numeric_edited={"WS-ED"},
    )
    assert "UT-DEEDIT-VALUE" not in code
    assert 'IF NOT (WS-ED = "  5" OR "  6")' in code


# Regression: bug hunt of 2026-11-05 on the .cut suite language and the CLI
# (executed counterpart:
# tests/integration/test_cut_suite_language.py). An EXPECT / MOVE
# name declared in two groups (one copybook COPYed twice with REPLACING) and
# not qualified, or qualified by a group it is not in, passed lint; cobc then
# rejected the driver ("ambiguous; needs qualification") and lu mock blamed
# itself.
from pathlib import Path

from lucille.mock.dsl.cut_names import check_cut_data_names, data_item_paths
from lucille.mock.dsl.parser import parse_cut
from lucille.mock.engine.checks import run_static_checks

# --- 3. ambiguous / wrongly qualified names ---------------------------------

TWICE = """\
       IDENTIFICATION DIVISION.
       PROGRAM-ID. TWICE.
       DATA DIVISION.
       WORKING-STORAGE SECTION.
       01  CUST-REC.
           05  CUST-ID        PIC 9(5).
               88 CUST-OK     VALUE 1.
       01  OUTER.
           05  CUST-ID        PIC 9(5).
               88 CUST-OK     VALUE 1.
           05  ONLY-HERE      PIC 9.
       01  WS-B               PIC 9(5).
       PROCEDURE DIVISION.
       MAIN-PARA.
           MOVE 1 TO CUST-ID OF CUST-REC
           GOBACK.
"""


def _problems(tmp_path: Path, cut_text: str, program: str = TWICE) -> list[str]:
    source = tmp_path / "TWICE.cbl"
    source.write_text(program)
    cut = tmp_path / "TWICE.cut"
    cut.write_text(cut_text)
    return run_static_checks(source, cut, None).problems


def test_an_unqualified_name_declared_twice_is_refused_at_its_cut_line(tmp_path):
    problems = _problems(
        tmp_path,
        'TESTSUITE "s"\n'
        'TESTCASE "c"\n'
        "    MOVE CUST-ID TO WS-B\n"
        "    PERFORM MAIN-PARA\n"
        "    EXPECT CUST-ID TO BE 1\n"
        "    EXPECT CUST-OK TO BE TRUE\n",
    )
    ambiguous = [p for p in problems if "AMBIGUOUS_DATA_NAME" in p]
    assert ambiguous == [
        "refused (AMBIGUOUS_DATA_NAME): .cut line 3: MOVE value CUST-ID is "
        "ambiguous in TWICE -- CUST-ID is declared 2 times; qualify it, e.g. "
        "CUST-ID OF CUST-REC or CUST-ID OF OUTER",
        "refused (AMBIGUOUS_DATA_NAME): .cut line 5: EXPECT CUST-ID is "
        "ambiguous in TWICE -- CUST-ID is declared 2 times; qualify it, e.g. "
        "CUST-ID OF CUST-REC or CUST-ID OF OUTER",
        "refused (AMBIGUOUS_DATA_NAME): .cut line 6: EXPECT CUST-OK is "
        "ambiguous in TWICE -- CUST-OK is declared 2 times; qualify it, e.g. "
        "CUST-OK OF CUST-REC or CUST-OK OF OUTER",
    ]


def test_a_qualifier_the_name_is_not_inside_is_refused(tmp_path):
    problems = _problems(
        tmp_path,
        'TESTSUITE "s"\n'
        'TESTCASE "c"\n'
        "    MOVE 4 TO ONLY-HERE OF CUST-REC\n"
        "    PERFORM MAIN-PARA\n"
        "    EXPECT CUST-ID OF WS-B TO BE 1\n",
    )
    ambiguous = [p for p in problems if "AMBIGUOUS_DATA_NAME" in p]
    assert len(ambiguous) == 2
    assert (
        ".cut line 3: MOVE target ONLY-HERE OF CUST-REC names no data item"
        in (ambiguous[0])
    )
    assert "it is declared as ONLY-HERE OF OUTER" in ambiguous[0]
    assert ".cut line 5: EXPECT CUST-ID OF WS-B names no data item" in ambiguous[1]


def test_well_qualified_names_pass(tmp_path):
    problems = _problems(
        tmp_path,
        'TESTSUITE "s"\n'
        'TESTCASE "c"\n'
        "    MOVE 3 TO CUST-ID IN OUTER\n"
        "    MOVE CUST-ID OF CUST-REC TO WS-B\n"
        "    PERFORM MAIN-PARA\n"
        "    EXPECT CUST-ID OF CUST-REC TO BE 1\n"
        "    EXPECT CUST-OK OF CUST-ID OF OUTER TO BE FALSE\n"
        "    EXPECT ONLY-HERE TO BE 0\n"
        "    EXPECT ONLY-HERE OF OUTER TO BE 0\n",
    )
    assert problems == []


def test_a_contained_program_or_an_fd_qualifier_is_left_to_cobc():
    nested = TWICE.replace(
        "           GOBACK.\n",
        "           GOBACK.\n"
        "       IDENTIFICATION DIVISION.\n"
        "       PROGRAM-ID. INNER.\n"
        "       END PROGRAM INNER.\n",
    )

    suite = parse_cut(
        'TESTSUITE "s"\nTESTCASE "c"\n    PERFORM MAIN-PARA\n'
        "    EXPECT CUST-ID TO BE 1\n"
        "    EXPECT CUST-ID OF CUST-REC OF IN-FILE TO BE 1\n"
    )
    single = parse(TWICE, recovery=FAIL_FAST, filename="TWICE.cbl").ast
    reasons = check_cut_data_names(suite, nested.splitlines(), "TWICE", single)
    assert not [r for r in reasons if r.code == "AMBIGUOUS_DATA_NAME"]
    reasons = check_cut_data_names(suite, TWICE.splitlines(), "TWICE", single)
    assert [r.message for r in reasons if r.code == "AMBIGUOUS_DATA_NAME"] == [
        ".cut line 4: EXPECT CUST-ID is ambiguous in TWICE -- CUST-ID is "
        "declared 2 times; qualify it, e.g. CUST-ID OF CUST-REC or "
        "CUST-ID OF OUTER"
    ]
    assert data_item_paths(single)["CUST-OK"] == [
        ("CUST-ID", "CUST-REC"),
        ("CUST-ID", "OUTER"),
    ]


# Issue #252 (option 1): .cut data-names may be qualified with OF/IN, the
# only way to name a field declared under two records.

PROGRAM_LINES = [
    "       01  IN-REC.",
    "           05  CUST-ID    PIC X(5).",
    "       01  OUT-REC.",
    "           05  CUST-ID    PIC X(5).",
    "           05  CUST-TAB   PIC X OCCURS 3.",
]

CUT = (
    'TESTSUITE "q"\nTESTCASE "c"\n'
    '    MOVE "A0001" TO CUST-ID OF IN-REC\n'
    "    PERFORM MAIN-PARA\n"
    '    EXPECT CUST-ID OF OUT-REC TO BE "A0001"\n'
    '    EXPECT CUST-TAB IN OUT-REC (2) NOT TO BE "X"\n'
)


def test_qualified_move_and_expect_parse_verbatim_issue_252():
    case = parse_cut(CUT).test_cases[0]
    assert case.setup_moves == [('"A0001"', "CUST-ID OF IN-REC")]
    names = [e.data_name for e in case.expectations]
    assert names == ["CUST-ID OF OUT-REC", "CUST-TAB IN OUT-REC (2)"]


def test_qualified_capture_target_parses_issue_252():
    suite = parse_cut(
        'TESTSUITE "q"\nTESTCASE "c"\n    MOCK CALL "SVC"\n'
        "        CAPTURE ARG 1 INTO CUST-ID OF OUT-REC\n    END-MOCK\n"
        "    PERFORM MAIN-PARA\n"
    )
    assert suite.test_cases[0].mocks[0].captures[0][1] == "CUST-ID OF OUT-REC"


def test_each_qualifier_word_is_checked_issue_252():
    assert check_cut_data_names(parse_cut(CUT), PROGRAM_LINES) == []
    typo = CUT.replace("OF OUT-REC TO", "OF OUT-RECX TO")
    reasons = check_cut_data_names(parse_cut(typo), PROGRAM_LINES)
    assert [r.message for r in reasons] == [
        ".cut line 5: EXPECT OUT-RECX is not a data item"
    ]


def test_dotted_name_hint_suggests_cobol_qualification_issue_252():
    with pytest.raises(CutParseError, match="'CUST-ID OF IN-REC'"):
        parse_cut(CUT.replace("CUST-ID OF OUT-REC", "IN-REC.CUST-ID"))


def test_qualified_stub_is_recordable_and_reads_back_issue_252():
    cut = CUT + "    *> STUB EXPECT CUST-ID OF OUT-REC\n"
    scan = scan_stub_expectations(cut, parse_cut(cut))
    assert [s.data_name for s in scan.stubs] == ["CUST-ID OF OUT-REC"]
    assert scan.skipped == []
    m = _RECORD_RE.match("__LUCILLE__ RECORD 001 CUST-ID OF OUT-REC: A0001")
    assert m is not None and m.group("name") == "CUST-ID OF OUT-REC"
    assert picture_for("CUST-ID OF OUT-REC (1)", {"CUST-ID": "X(5)"}) == "X(5)"
