"""Terminator planning: SECTION modes, shared lines and going back to the test."""

from lucille.mock.analysis.refusal import check_terminator_layout, find_terminator_plans
from lucille.mock.model import MockTestCase, MockTestSuite
from tests.mock.unit.terminators._helpers import (
    GO_TO_OWN_PARAGRAPH_UNSAFE_SOURCE,
    SAFE_CHAIN_SOURCE,
    _analyze,
    _suite,
)

SHARED_LINE_SOURCE = """\
       IDENTIFICATION DIVISION.
       PROGRAM-ID. TERMSHARE.

       DATA DIVISION.
       WORKING-STORAGE SECTION.
       01  WS-RESULT           PIC 9(4) VALUE 0.

       PROCEDURE DIVISION.
       0000-MAIN-PROCESS.
           MOVE 1 TO WS-RESULT STOP RUN.
"""


CHAIN_SHARED_LINE_SOURCE = """\
       IDENTIFICATION DIVISION.
       PROGRAM-ID. CHAINSHARE.

       DATA DIVISION.
       WORKING-STORAGE SECTION.
       01  WS-A                PIC 9.

       PROCEDURE DIVISION.
       0000-MAIN-PROCESS.
           MOVE 1 TO WS-A PERFORM 1000-WRAPPER.

       1000-WRAPPER.
           STOP RUN.
"""


SECTION_UNSAFE_SOURCE = """\
       IDENTIFICATION DIVISION.
       PROGRAM-ID. SECTUNSAFE.

       PROCEDURE DIVISION.
       0000-MAIN-PROCESS.
           PERFORM 1000-SECTION
           STOP RUN.

       1000-SECTION SECTION.
       1000-DO-WORK.
           DISPLAY "WORK".
"""


SECTION_OWN_PARAGRAPH_UNSAFE_SOURCE = """\
       IDENTIFICATION DIVISION.
       PROGRAM-ID. SECTOWNPARA.

       PROCEDURE DIVISION.
       0000-MAIN-SECTION SECTION.
       0000-MAIN-PROCESS.
           STOP RUN.
"""


CHAIN_SECTION_STILL_UNSAFE_SOURCE = """\
       IDENTIFICATION DIVISION.
       PROGRAM-ID. CHAINSECTUNSAFE.

       PROCEDURE DIVISION.
       0000-MAIN-PROCESS.
           PERFORM 1000-SECTION
           STOP RUN.

       9000-ALSO-CALLS-DIRECTLY.
           PERFORM 1000-DO-WORK.

       1000-SECTION SECTION.
       1000-DO-WORK.
           DISPLAY "WORK".
"""


SECTION_FIRST_PARAGRAPH_SAFE_SOURCE = """\
       IDENTIFICATION DIVISION.
       PROGRAM-ID. SECTFIRSTSAFE.

       DATA DIVISION.
       WORKING-STORAGE SECTION.
       01  WS-RESULT           PIC 9(4) VALUE 0.

       PROCEDURE DIVISION.
       0000-MAIN-PROCESS.
           PERFORM 1000-TERM-SECTION
           DISPLAY "AFTER-SECTION".

       1000-TERM-SECTION SECTION.
       1000-TERM-FIRST.
           MOVE 1 TO WS-RESULT
           STOP RUN.
       1000-TERM-SECOND.
           MOVE 999 TO WS-RESULT.
"""


SECTION_LATER_PARAGRAPH_UNSAFE_SOURCE = """\
       IDENTIFICATION DIVISION.
       PROGRAM-ID. SECTLATERUNSAFE.

       PROCEDURE DIVISION.
       0000-MAIN-PROCESS.
           PERFORM 1000-TERM-SECTION.

       1000-TERM-SECTION SECTION.
       1000-TERM-FIRST.
           DISPLAY "FIRST".
       1000-TERM-SECOND.
           STOP RUN.
"""


def test_section_touched_only_via_safe_entry_no_longer_refuses():
    """SECTION_UNSAFE_SOURCE's terminator sits directly in
    0000-MAIN-PROCESS, a top-level paragraph -- the chain merely PERFORMs
    1000-SECTION on the way, and 1000-SECTION's only paragraph
    (1000-DO-WORK) is never GO TO'd or directly PERFORMed anywhere else,
    so it's a safe section entry
    (design/mock/2026-07-10-section-scoped-terminator-support-design.md). This
    used to refuse under the old blanket "any SECTION anywhere in the
    chain is unsafe" check; now it's correctly recognized as safe. The
    terminator's own paragraph is still top-level, so exit_kind stays
    PARAGRAPH -- this test is about the chain-level check, not the
    terminator's own paragraph classification (see
    test_terminator_in_safe_section_first_paragraph_is_accepted for
    that)."""
    program, surface, scope_map, lines = _analyze(SECTION_UNSAFE_SOURCE)
    plans, reasons = find_terminator_plans(surface, program, _suite(), scope_map, lines)
    assert reasons == []
    assert len(plans) == 1
    assert plans[0].exit_kind == "PARAGRAPH"


def test_chain_touching_a_genuinely_unsafe_section_still_refuses():
    """Unlike SECTION_UNSAFE_SOURCE, 1000-DO-WORK here is ALSO directly
    PERFORMed by 9000-ALSO-CALLS-DIRECTLY -- a second entry path -- so
    1000-SECTION is NOT a safe entry, and the terminator (still in the
    top-level 0000-MAIN-PROCESS) must still refuse via
    chain_section_names."""
    program, surface, scope_map, lines = _analyze(CHAIN_SECTION_STILL_UNSAFE_SOURCE)
    plans, reasons = find_terminator_plans(surface, program, _suite(), scope_map, lines)
    assert [p.exit_kind for p in plans] == ["RETURN"]
    assert reasons == []


def test_terminator_in_safe_section_first_paragraph_is_accepted():
    """The core shape-1 feature: STOP RUN sits in 1000-TERM-FIRST, the
    first paragraph of 1000-TERM-SECTION, entered only via PERFORM
    1000-TERM-SECTION. Whether 1000-TERM-SECOND actually fails to run at
    real GnuCOBOL runtime is the integration test's job
    (tests/integration/test_terminator_support.py) -- here we confirm the
    plan itself: SECTION exit kind, and the section-name PERFORM captured
    as a chain_performs edge (0000-MAIN-PROCESS has a DISPLAY after it,
    so it needs the standard post-PERFORM flag check)."""
    program, surface, scope_map, lines = _analyze(SECTION_FIRST_PARAGRAPH_SAFE_SOURCE)
    plans, reasons = find_terminator_plans(surface, program, _suite(), scope_map, lines)
    assert reasons == []
    assert len(plans) == 1
    assert plans[0].site.paragraph_name == "1000-TERM-FIRST"
    assert plans[0].exit_kind == "SECTION"
    assert {p.target_paragraph for p in plans[0].chain_performs} == {
        "1000-TERM-SECTION"
    }


def test_terminator_in_safe_section_reached_directly_by_test_target():
    """When the test's own PERFORM_TARGET names the section directly,
    there's no intermediate chain at all -- mirrors how a top-level
    terminator directly in perform_target needs no chain_performs
    (test_find_terminator_plans_accepts_a_safe_plain_perform_chain)."""
    program, surface, scope_map, lines = _analyze(SECTION_FIRST_PARAGRAPH_SAFE_SOURCE)
    suite = _suite(perform_target="1000-TERM-SECTION")
    plans, reasons = find_terminator_plans(surface, program, suite, scope_map, lines)
    assert reasons == []
    assert len(plans) == 1
    assert plans[0].exit_kind == "SECTION"
    assert plans[0].chain_performs == []


def test_terminator_in_a_later_section_paragraph_reached_by_fall_through():
    """Shape 2 of design/mock/2026-07-10-section-scoped-terminator-support-design.md,
    supported since 2026-10-27: 1000-TERM-SECOND runs inside the `PERFORM
    1000-TERM-SECTION` range by falling through from 1000-TERM-FIRST, so it
    leaves with EXIT SECTION (verified against GnuCOBOL 3.2, see
    design/mock/2026-10-27-section-member-terminators-design.md)."""
    program, surface, scope_map, lines = _analyze(SECTION_LATER_PARAGRAPH_UNSAFE_SOURCE)
    plans, reasons = find_terminator_plans(surface, program, _suite(), scope_map, lines)
    assert reasons == []
    assert len(plans) == 1
    assert plans[0].site.paragraph_name == "1000-TERM-SECOND"
    assert plans[0].exit_kind == "SECTION"


def test_later_section_paragraph_after_a_diverting_one_is_not_in_section_mode():
    """A member after one that provably diverts (its last statement is a
    GOBACK) is never reached by fall-through, so PERFORMing it by name is
    its only entry and EXIT PARAGRAPH returns from it."""
    source = """\
       IDENTIFICATION DIVISION.
       PROGRAM-ID. SECTMODES.
       DATA DIVISION.
       WORKING-STORAGE SECTION.
       01  WS-RC PIC 9 VALUE 0.
       PROCEDURE DIVISION.
       A000-MAIN SECTION.
       A000-START.
           PERFORM A100-CHECK
           GOBACK.
       A100-CHECK.
           IF WS-RC NOT = 0
               STOP RUN
           END-IF
           DISPLAY "CHECKED".
"""
    program, surface, scope_map, lines = _analyze(source)
    plans, reasons = find_terminator_plans(
        surface, program, _suite("A000-START"), scope_map, lines
    )
    assert reasons == []
    kinds = {p.site.paragraph_name: p.exit_kind for p in plans}
    assert kinds == {"A000-START": "PARAGRAPH", "A100-CHECK": "PARAGRAPH"}
    # The PERFORM in A000-START is a chain edge of a by-name entry: its
    # check exits the paragraph, not the section.
    for plan in plans:
        assert set(plan.chain_exit_kinds.values()) <= {"PARAGRAPH"}

    # Entered as the whole section instead, A000-START runs in section mode.
    plans, reasons = find_terminator_plans(
        surface, program, _suite("A000-MAIN"), scope_map, lines
    )
    assert reasons == []
    kinds = {p.site.paragraph_name: p.exit_kind for p in plans}
    assert kinds == {"A000-START": "SECTION", "A100-CHECK": "PARAGRAPH"}
    perform = plans[0].chain_performs[0]
    assert plans[0].chain_exit_kinds[id(perform)] == "SECTION"


def test_section_member_entered_both_ways_still_refuses():
    """A000-START is PERFORMed by name by one case and runs as the section's
    range for another: no single EXIT verb returns from it."""

    program, surface, scope_map, lines = _analyze(SECTION_OWN_PARAGRAPH_UNSAFE_SOURCE)
    suite = MockTestSuite(
        name="S",
        test_cases=[
            MockTestCase(name="a", perform_target="0000-MAIN-PROCESS"),
            MockTestCase(name="b", perform_target="0000-MAIN-SECTION"),
        ],
    )
    plans, reasons = find_terminator_plans(surface, program, suite, scope_map, lines)
    assert [p.exit_kind for p in plans] == ["RETURN"]
    assert reasons == []


def test_section_member_inside_a_thru_range_still_refuses():
    source = """\
       IDENTIFICATION DIVISION.
       PROGRAM-ID. SECTTHRU.
       PROCEDURE DIVISION.
       0000-MAIN-PROCESS.
           PERFORM 1000-A THRU 1000-B
           PERFORM 1000-B.
       1000-S SECTION.
       1000-A.
           DISPLAY "A".
       1000-B.
           STOP RUN.
"""
    program, surface, scope_map, lines = _analyze(source)
    plans, reasons = find_terminator_plans(surface, program, _suite(), scope_map, lines)
    assert [p.exit_kind for p in plans] == ["RETURN"]
    assert reasons == []


def _section_refusals(source, perform_target):
    program, surface, scope_map, lines = _analyze(source)
    plans, reasons = find_terminator_plans(
        surface, program, _suite(perform_target), scope_map, lines
    )
    return plans, reasons


def test_section_range_running_an_unmoded_member_refuses():
    """`PERFORM A000-MAIN` falls into A010-MID, which is also PERFORMed by
    name elsewhere and so has no mode: its PERFORM X100-CHK would run
    with no early-exit check after it, and A020-END would still run after
    the GOBACK (review of 2026-10-27, reproduced on GnuCOBOL 3.2)."""
    source = """\
       IDENTIFICATION DIVISION.
       PROGRAM-ID. SEC1.
       DATA DIVISION.
       WORKING-STORAGE SECTION.
       01  WS-N       PIC 99 VALUE 0.
       01  WS-STEP    PIC X(10) VALUE SPACES.
       PROCEDURE DIVISION.
       A000-MAIN SECTION.
       A000-START.
           PERFORM X100-CHK
           MOVE 'ONE' TO WS-STEP.
       A010-MID.
           PERFORM X100-CHK
           MOVE 'AFTER' TO WS-STEP.
       A020-END.
           MOVE 'END' TO WS-STEP.
       Q000-OTHER SECTION.
       Q000-P.
           PERFORM A010-MID.
       X000-SUBS SECTION.
       X100-CHK.
           ADD 1 TO WS-N
           IF WS-N = 2
               MOVE 'STOPPED' TO WS-STEP
               GOBACK
           END-IF.
"""
    plans, reasons = _section_refusals(source, "A000-MAIN")
    assert [p.exit_kind for p in plans] == ["RETURN"]
    assert reasons == []


def test_trailing_exit_paragraph_does_not_end_a_section_range():
    """Inside `PERFORM A000-MAIN`, A000-START's trailing EXIT PARAGRAPH
    only ends that paragraph: control falls into A010-CHK, which is also
    PERFORMed by name -- entered two ways, so it refuses rather than get
    an EXIT PARAGRAPH that would let A020-END run."""
    source = """\
       IDENTIFICATION DIVISION.
       PROGRAM-ID. SEC3.
       DATA DIVISION.
       WORKING-STORAGE SECTION.
       01  WS-N       PIC 99 VALUE 0.
       01  WS-STEP    PIC X(10) VALUE SPACES.
       PROCEDURE DIVISION.
       A000-MAIN SECTION.
       A000-START.
           PERFORM A010-CHK
           MOVE 'ONE' TO WS-STEP
           EXIT PARAGRAPH.
       A010-CHK.
           ADD 1 TO WS-N
           IF WS-N = 2
               MOVE 'STOPPED' TO WS-STEP
               GOBACK
           END-IF.
       A020-END.
           MOVE 'END' TO WS-STEP.
"""
    plans, reasons = _section_refusals(source, "A000-MAIN")
    assert [p.exit_kind for p in plans] == ["RETURN"]
    assert reasons == []


def test_sort_procedure_members_get_no_mode():
    from lucille.mock.analysis.refusal import _section_member_modes

    source = """\
       IDENTIFICATION DIVISION.
       PROGRAM-ID. SECSORT.
       ENVIRONMENT DIVISION.
       INPUT-OUTPUT SECTION.
       FILE-CONTROL.
           SELECT SORT-FILE ASSIGN TO SORTWK.
       DATA DIVISION.
       FILE SECTION.
       SD  SORT-FILE.
       01  SORT-REC PIC X(10).
       PROCEDURE DIVISION.
       A000-MAIN SECTION.
       A000-START.
           SORT SORT-FILE ON ASCENDING KEY SORT-REC
               INPUT PROCEDURE B000-IN
               GIVING SORT-FILE
           PERFORM B010-FEED
           GOBACK.
       B000-IN SECTION.
       B010-FEED.
           RELEASE SORT-REC.
"""
    program, _, _, _ = _analyze(source)
    modes = _section_member_modes(program, paragraph_entries={"A000-START"})
    assert modes.get("A000-START") == "PARAGRAPH"
    assert "B010-FEED" not in modes


def test_xml_parse_processing_procedure_members_get_no_mode():
    from lucille.mock.analysis.refusal import _section_member_modes

    source = """\
       IDENTIFICATION DIVISION.
       PROGRAM-ID. XMLP.
       DATA DIVISION.
       WORKING-STORAGE SECTION.
       01  WS-DOC     PIC X(20) VALUE '<a>1</a>'.
       PROCEDURE DIVISION.
       A000-MAIN SECTION.
       A000-START.
           PERFORM B010-HND
           XML PARSE WS-DOC PROCESSING PROCEDURE B010-HND
           END-XML
           GOBACK.
       B000-H SECTION.
       B010-HND.
           GOBACK.
"""
    program, _, _, _ = _analyze(source)
    modes = _section_member_modes(program, paragraph_entries={"A000-START"})
    assert modes.get("A000-START") == "PARAGRAPH"
    assert "B010-HND" not in modes


def test_section_own_paragraph_reached_by_name_is_accepted():
    """Shape 3, supported since 2026-10-27: the terminator's own paragraph
    is a SECTION member PERFORMed by its own name (here the case's own
    target) and never entered as its section's range, so its range is the
    paragraph alone and EXIT PARAGRAPH returns from it."""
    program, surface, scope_map, lines = _analyze(SECTION_OWN_PARAGRAPH_UNSAFE_SOURCE)
    plans, reasons = find_terminator_plans(surface, program, _suite(), scope_map, lines)
    assert reasons == []
    assert len(plans) == 1
    assert plans[0].exit_kind == "PARAGRAPH"


def test_terminator_sharing_its_line_refuses():
    """Complements Task 2's direct source_map.py test: here the same
    shared-line shape is checked through the full find_terminator_plans
    path, proving the span-validation wiring actually runs."""
    program, surface, scope_map, lines = _analyze(SHARED_LINE_SOURCE)
    plans, reasons = find_terminator_plans(surface, program, _suite(), scope_map, lines)
    assert plans == []
    assert len(reasons) == 1
    assert reasons[0].code == "UNSUPPORTED_TERMINATOR_LAYOUT"
    assert "does not start its own line" in reasons[0].message


def test_intermediate_perform_sharing_its_line_refuses():
    """The terminator itself (STOP RUN in 1000-WRAPPER) is perfectly safe
    on its own -- the problem is the intermediate PERFORM 1000-WRAPPER in
    0000-MAIN-PROCESS sharing its line with a MOVE. Proves
    statement_top_level_problem is actually being called against
    chain_performs, not just built and left unused."""
    program, surface, scope_map, lines = _analyze(CHAIN_SHARED_LINE_SOURCE)
    plans, reasons = find_terminator_plans(surface, program, _suite(), scope_map, lines)
    assert [p.exit_kind for p in plans] == ["RETURN"]
    assert reasons == []


def test_check_terminator_layout_is_reasons_only():
    program, surface, scope_map, lines = _analyze(SAFE_CHAIN_SOURCE)
    assert check_terminator_layout(surface, program, _suite(), scope_map, lines) == []

    program, surface, scope_map, lines = _analyze(GO_TO_SHARED_LINE_SOURCE)
    reasons = check_terminator_layout(surface, program, _suite(), scope_map, lines)
    assert len(reasons) == 1
    assert reasons[0].code == "UNSUPPORTED_TERMINATOR_LAYOUT"


# The STOP RUN of GO_TO_OWN_PARAGRAPH_UNSAFE_SOURCE, sharing its line: no
# EXIT verb returns from a GO TO target, and the GOBACK to the test cannot
# be spliced in without corrupting the DISPLAY.
GO_TO_SHARED_LINE_SOURCE = GO_TO_OWN_PARAGRAPH_UNSAFE_SOURCE.replace(
    "           STOP RUN.\n", '           DISPLAY "X" STOP RUN.\n'
)


def test_a_terminator_no_exit_verb_returns_from_goes_back_to_the_test():
    """A GO TO target's STOP RUN cannot use EXIT PARAGRAPH, so it GOBACKs
    to the test from the driver's call frame (`exit_kind` "RETURN"), and
    the driver must then CALL each case through that frame."""
    from lucille.mock.analysis.refusal import needs_call_frame

    program, surface, scope_map, lines = _analyze(GO_TO_OWN_PARAGRAPH_UNSAFE_SOURCE)
    plans, reasons = find_terminator_plans(surface, program, _suite(), scope_map, lines)
    assert [p.exit_kind for p in plans] == ["RETURN"] and reasons == []
    assert needs_call_frame(plans)
    assert not needs_call_frame([])


def test_a_terminator_sharing_its_line_cannot_go_back_to_the_test():
    program, surface, scope_map, lines = _analyze(GO_TO_SHARED_LINE_SOURCE)
    plans, reasons = find_terminator_plans(surface, program, _suite(), scope_map, lines)
    assert plans == []
    assert [r.code for r in reasons] == ["UNSUPPORTED_TERMINATOR_LAYOUT"]
    assert "nor can it GOBACK to the test" in reasons[0].message


SORT_PROCEDURE_TERMINATOR_SOURCE = """\
       IDENTIFICATION DIVISION.
       PROGRAM-ID. SORTSTOP.
       ENVIRONMENT DIVISION.
       INPUT-OUTPUT SECTION.
       FILE-CONTROL.
           SELECT SORT-FILE ASSIGN TO "SRT".
       DATA DIVISION.
       FILE SECTION.
       SD  SORT-FILE.
       01  SORT-REC PIC X(10).
       PROCEDURE DIVISION.
       0000-MAIN-PROCESS.
           SORT SORT-FILE ON ASCENDING KEY SORT-REC
               INPUT PROCEDURE IS 1000-FEED
               GIVING SORT-FILE.
       1000-FEED.
           GO TO 1000-STOP.
       1000-STOP.
           STOP RUN.
"""


def test_a_terminator_inside_a_sort_procedure_can_go_back_to_the_test():
    """GnuCOBOL ends the active SORT when the CALL returns, and the next
    case's SORT starts afresh, so a GOBACK may leave a SORT procedure."""
    from lucille.mock.analysis.refusal._plans import (
        _perform_frame_reach,
        _return_problem,
    )

    program, surface, _, _ = _analyze(SORT_PROCEDURE_TERMINATOR_SOURCE)
    entered = _perform_frame_reach(program, {}, procedures_only=True)
    site = next(s for s in surface.boundary_sites if s.label == "STOP RUN")
    assert _return_problem(site, entered) is None
    xml = {site.paragraph_name: "the XML PARSE procedure P at line 9"}
    assert "XML PARSE" in (_return_problem(site, xml) or "")
