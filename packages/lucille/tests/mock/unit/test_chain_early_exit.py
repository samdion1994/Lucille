"""Chained PERFORMs get their early-exit check where the PERFORM sits (IF branches, WHEN, inline PERFORM bodies, sections)."""

import pytest

from lucille.cobol.api import normalize_fixed_format
from lucille.mock.analysis.mock_surface import analyze
from lucille.mock.analysis.refusal import find_terminator_plans
from lucille.mock.analysis.source_map import (
    annotate_nested_sites,
    collect_boundaries,
    collect_scope_map,
)
from lucille.mock.model import MockTestCase, MockTestSuite
from lucille.mock.splicer.injector import build_chain_check
from lucille.mock.splicer.naming import TallyRegistry
from lucille.mock.splicer.orchestrator import splice_program
from tests.cobol._builders import FAIL_FAST, parse

# Issue #337: a chain PERFORM nested in an IF branch, an EVALUATE WHEN or
# an inline PERFORM body gets its early-exit check right after the PERFORM,
# inside that branch -- not after the enclosing END-IF/END-EVALUATE/
# END-PERFORM, where the rest of the branch (or the next loop iteration)
# would still run after the program should have ended.

SOURCE = """\
       IDENTIFICATION DIVISION.
       PROGRAM-ID. NESTCHK.
       DATA DIVISION.
       WORKING-STORAGE SECTION.
       01 WS-CNT  PIC 9(3) VALUE 2.
       01 WS-POST PIC 9(3) VALUE 0.
       01 WS-FLAG PIC X VALUE "Y".
       PROCEDURE DIVISION.
       IF-PARA.
           IF WS-FLAG = "Y"
               PERFORM STEP-PARA
               ADD 1 TO WS-POST
           END-IF
           GOBACK.
       EV-PARA.
           EVALUATE WS-FLAG
               WHEN "Y"
                   PERFORM STEP-PARA
                   MOVE 1 TO WS-POST
               WHEN OTHER
                   CONTINUE
           END-EVALUATE
           GOBACK.
       LOOP-PARA.
           PERFORM UNTIL WS-CNT >= 5
               PERFORM STEP-PARA
           END-PERFORM
           GOBACK.
       GLUED-PARA.
           IF WS-FLAG = "Y"
               PERFORM STEP-PARA ADD 1 TO WS-POST
           END-IF
           GOBACK.
       STEP-PARA.
           ADD 1 TO WS-CNT
           IF WS-CNT = 3
               DISPLAY "FATAL"
               GOBACK
           END-IF.
"""


def _plan(target):
    result = parse(SOURCE, recovery=FAIL_FAST, filename="nestchk.cbl")
    assert result.success, result.errors
    surface = analyze(result.ast)
    lines = normalize_fixed_format(SOURCE.splitlines()).splitlines()
    scope_map = collect_scope_map(result.ast, lines)
    annotate_nested_sites(surface, scope_map, lines)
    suite = MockTestSuite(
        name="T", test_cases=[MockTestCase(name="c", perform_target=target)]
    )
    plans, reasons = find_terminator_plans(surface, result.ast, suite, scope_map, lines)
    return result, surface, lines, suite, plans, reasons


def _splice(target):
    result, surface, lines, suite, plans, reasons = _plan(target)
    assert reasons == []
    return splice_program(
        lines,
        collect_boundaries(result.ast),
        surface,
        suite,
        TallyRegistry(suite),
        plans,
    )


def _line_after_perform(spliced, paragraph):
    header = next(i for i, line in enumerate(spliced) if f"{paragraph}." in line)
    index = next(
        i
        for i, line in enumerate(spliced)
        if i > header and "PERFORM STEP-PARA" in line
    )
    return spliced[index + 1].strip()


def test_check_lands_inside_the_if_branch_issue_337():
    spliced = _splice("IF-PARA")
    assert _line_after_perform(spliced, "IF-PARA") == 'IF UT-EARLY-EXIT = "Y"'
    check = next(i for i, line in enumerate(spliced) if "UT-EARLY-EXIT =" in line)
    post = next(i for i, line in enumerate(spliced) if "ADD 1 TO WS-POST" in line)
    assert check < post


def test_check_lands_inside_the_evaluate_when_issue_337():
    spliced = _splice("EV-PARA")
    assert _line_after_perform(spliced, "EV-PARA") == 'IF UT-EARLY-EXIT = "Y"'


def test_check_lands_inside_the_inline_perform_body_issue_337():
    spliced = _splice("LOOP-PARA")
    assert _line_after_perform(spliced, "LOOP-PARA") == 'IF UT-EARLY-EXIT = "Y"'
    header = next(i for i, line in enumerate(spliced) if "LOOP-PARA." in line)
    check = next(
        i for i, line in enumerate(spliced) if i > header and "UT-EARLY-EXIT =" in line
    )
    end_perform = next(i for i, line in enumerate(spliced) if "END-PERFORM" in line)
    assert check < end_perform


def test_nested_chain_perform_without_a_safe_span_goes_back_to_the_test_issue_337():
    """No early-exit check fits after the glued PERFORM, so the terminators
    GOBACK to the test from the driver's call frame instead (2026-11-03)."""
    *_, plans, reasons = _plan("GLUED-PARA")
    assert plans and {p.exit_kind for p in plans} == {"RETURN"}
    assert reasons == []


# Issue #338: a chain PERFORM in a SECTION's first paragraph (entered via
# PERFORM <section-name>) gets an `EXIT SECTION` early-exit check -- `EXIT
# PARAGRAPH` only left that paragraph, so control fell into the section's
# next paragraph after the neutralized STOP RUN.

SOURCE_2 = """\
       IDENTIFICATION DIVISION.
       PROGRAM-ID. SECCH.
       DATA DIVISION.
       WORKING-STORAGE SECTION.
       01 WS-X PIC 9 VALUE 0.
       01 WS-Y PIC 9 VALUE 0.
       PROCEDURE DIVISION.
       MAIN-PARA.
           PERFORM WORK-SEC
           GOBACK.
       ABEND-PARA.
           DISPLAY "FATAL"
           STOP RUN.
       WORK-SEC SECTION.
       W1.
           PERFORM ABEND-PARA
           MOVE 1 TO WS-X.
       W2.
           ADD 1 TO WS-Y.
"""


def _splice_2(target):
    result = parse(SOURCE_2, recovery=FAIL_FAST, filename="secch.cbl")
    assert result.success, result.errors
    surface = analyze(result.ast)
    lines = normalize_fixed_format(SOURCE_2.splitlines()).splitlines()
    scope_map = collect_scope_map(result.ast, lines)
    annotate_nested_sites(surface, scope_map, lines)
    suite = MockTestSuite(
        name="T", test_cases=[MockTestCase(name="c", perform_target=target)]
    )
    plans, reasons = find_terminator_plans(surface, result.ast, suite, scope_map, lines)
    assert reasons == []
    return splice_program(
        lines,
        collect_boundaries(result.ast),
        surface,
        suite,
        TallyRegistry(suite),
        plans,
    )


def _check_exit_after(spliced, statement):
    index = next(i for i, line in enumerate(spliced) if statement in line)
    assert spliced[index + 1].strip() == 'IF UT-EARLY-EXIT = "Y"'
    return spliced[index + 2].strip()


@pytest.mark.parametrize("target", ["MAIN-PARA", "WORK-SEC"])
def test_chain_check_in_a_section_first_paragraph_exits_the_section_issue_338(target):
    spliced = _splice_2(target)
    assert _check_exit_after(spliced, "PERFORM ABEND-PARA") == "EXIT SECTION"


def test_chain_check_in_a_top_level_paragraph_still_exits_the_paragraph_issue_338():
    spliced = _splice_2("MAIN-PARA")
    assert _check_exit_after(spliced, "PERFORM WORK-SEC") == "EXIT PARAGRAPH"


def test_build_chain_check_defaults_to_exit_paragraph_issue_338():
    assert build_chain_check()[1].strip() == "EXIT PARAGRAPH"
    assert build_chain_check("SECTION")[1].strip() == "EXIT SECTION"
