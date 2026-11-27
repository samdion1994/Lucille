"""Terminator planning: safe PERFORM chains, loops, _falls_through and GO TO fall-through hazards."""

from lucille.mock.analysis.refusal import (
    _falls_through,
    _go_to_fallthrough_targets,
    find_terminator_plans,
)
from lucille.mock.model import MockTestCase, MockTestSuite
from tests.mock.unit.terminators._helpers import (
    GO_TO_OWN_PARAGRAPH_UNSAFE_SOURCE,
    SAFE_CHAIN_SOURCE,
    _analyze,
    _paragraph,
    _suite,
)

GO_TO_UNSAFE_SOURCE = """\
       IDENTIFICATION DIVISION.
       PROGRAM-ID. GOTOUNSAFE.

       PROCEDURE DIVISION.
       0000-MAIN-PROCESS.
           PERFORM 1000-DO-WORK
           STOP RUN.

       1000-DO-WORK.
           DISPLAY "WORK".

       1000-DO-WORK-ALIAS.
           GO TO 1000-DO-WORK.
"""


LOOP_SAFE_SOURCE = """\
       IDENTIFICATION DIVISION.
       PROGRAM-ID. LOOPSAFE.

       DATA DIVISION.
       WORKING-STORAGE SECTION.
       01  WS-DONE             PIC X VALUE "N".

       PROCEDURE DIVISION.
       0000-MAIN-PROCESS.
           PERFORM 1000-LOOP-BODY UNTIL WS-DONE = "Y"
           STOP RUN.

       1000-LOOP-BODY.
           MOVE "Y" TO WS-DONE.
"""


LOOP_TERMINATOR_UNSAFE_SOURCE = """\
       IDENTIFICATION DIVISION.
       PROGRAM-ID. LOOPUNSAFE.

       DATA DIVISION.
       WORKING-STORAGE SECTION.
       01  WS-DONE             PIC X VALUE "N".

       PROCEDURE DIVISION.
       0000-MAIN-PROCESS.
           PERFORM 1000-LOOP-BODY UNTIL WS-DONE = "Y".

       1000-LOOP-BODY.
           STOP RUN.
"""


def test_find_terminator_plans_accepts_a_safe_plain_perform_chain():
    program, surface, scope_map, lines = _analyze(SAFE_CHAIN_SOURCE)
    plans, reasons = find_terminator_plans(surface, program, _suite(), scope_map, lines)
    assert reasons == []
    assert len(plans) == 1
    assert plans[0].site.label == "STOP RUN"
    assert plans[0].site.paragraph_name == "0000-MAIN-PROCESS"
    # PERFORM 1000-DO-WORK isn't on the path to the terminator (it's
    # directly in the target paragraph) but chain_performs is the whole
    # case's over-inclusive reachable set, not a precise per-terminator
    # path -- see find_terminator_plans' docstring.
    assert {p.target_paragraph for p in plans[0].chain_performs} == {"1000-DO-WORK"}


def test_find_terminator_plans_empty_when_unreachable():
    program, surface, scope_map, lines = _analyze(SAFE_CHAIN_SOURCE)
    suite = _suite(perform_target="1000-DO-WORK")
    plans, reasons = find_terminator_plans(surface, program, suite, scope_map, lines)
    assert plans == []
    assert reasons == []


def test_find_terminator_plans_includes_intermediate_perform_in_chain():
    source = """\
       IDENTIFICATION DIVISION.
       PROGRAM-ID. TWOLEVEL.

       PROCEDURE DIVISION.
       0000-MAIN-PROCESS.
           PERFORM 1000-WRAPPER.

       1000-WRAPPER.
           PERFORM 2000-INNER.

       2000-INNER.
           STOP RUN.
"""
    program, surface, scope_map, lines = _analyze(source)
    plans, reasons = find_terminator_plans(surface, program, _suite(), scope_map, lines)
    assert reasons == []
    assert len(plans) == 1
    # both PERFORM 1000-WRAPPER and PERFORM 2000-INNER are on the chain
    assert {p.target_paragraph for p in plans[0].chain_performs} == {
        "1000-WRAPPER",
        "2000-INNER",
    }


def test_looping_perform_is_a_chain_link_with_its_condition_extended():
    """An out-of-line PERFORM ... UNTIL on the chain gets a check after it
    like any chain PERFORM (it runs once, after the whole loop), and is
    listed in loop_performs so the splicer extends its UNTIL: without that
    an early exit inside the loop would just start the next iteration."""
    program, surface, scope_map, lines = _analyze(LOOP_SAFE_SOURCE)
    plans, reasons = find_terminator_plans(surface, program, _suite(), scope_map, lines)
    assert reasons == []
    assert len(plans) == 1
    assert [p.target_paragraph for p in plans[0].chain_performs] == ["1000-LOOP-BODY"]
    assert [p.target_paragraph for p in plans[0].loop_performs] == ["1000-LOOP-BODY"]


def test_terminator_reached_through_a_loop_body_is_planned():
    """STOP RUN inside 1000-LOOP-BODY, reached only as the target of a
    PERFORM ... UNTIL. It used to refuse: the neutralized STOP RUN returned
    into the loop, which kept iterating instead of stopping. The loop's
    UNTIL now also tests UT-EARLY-EXIT (loop_performs), so the loop ends on
    its next test and the check after it carries the exit on."""
    program, surface, scope_map, lines = _analyze(LOOP_TERMINATOR_UNSAFE_SOURCE)
    plans, reasons = find_terminator_plans(surface, program, _suite(), scope_map, lines)
    assert reasons == []
    assert len(plans) == 1
    assert plans[0].site.paragraph_name == "1000-LOOP-BODY"
    assert [p.target_paragraph for p in plans[0].loop_performs] == ["1000-LOOP-BODY"]


LOOP_TERMINATOR_TIMES_SOURCE = """\
       IDENTIFICATION DIVISION.
       PROGRAM-ID. LOOPTIMES.

       PROCEDURE DIVISION.
       0000-MAIN-PROCESS.
           PERFORM 1000-LOOP-BODY 3 TIMES.

       1000-LOOP-BODY.
           STOP RUN.
"""


def test_terminator_reached_only_through_a_times_loop_refuses():
    """PERFORM ... TIMES has no condition to extend with the early-exit
    flag, so it stays off the chain and its target's terminator refuses."""
    program, surface, scope_map, lines = _analyze(LOOP_TERMINATOR_TIMES_SOURCE)
    plans, reasons = find_terminator_plans(surface, program, _suite(), scope_map, lines)
    assert [p.exit_kind for p in plans] == ["RETURN"]
    assert reasons == []


LOOP_TERMINATOR_UNSAFE_VARYING_SOURCE = """\
       IDENTIFICATION DIVISION.
       PROGRAM-ID. LOOPUNSAFEVARY.

       DATA DIVISION.
       WORKING-STORAGE SECTION.
       01  WS-I                PIC 9(2) VALUE 0.

       PROCEDURE DIVISION.
       0000-MAIN-PROCESS.
           PERFORM 1000-LOOP-BODY
               VARYING WS-I FROM 1 BY 1 UNTIL WS-I > 5.

       1000-LOOP-BODY.
           STOP RUN.
"""


def test_terminator_reached_only_through_a_varying_loop_body_refuses():
    """The out-of-line PERFORM ... VARYING form is not extended like UNTIL:
    the counter is stepped before the condition is tested again, so the
    test would see it one step past where the real run stops. Still a dead
    end, still refused."""
    program, surface, scope_map, lines = _analyze(LOOP_TERMINATOR_UNSAFE_VARYING_SOURCE)
    plans, reasons = find_terminator_plans(surface, program, _suite(), scope_map, lines)
    assert [p.exit_kind for p in plans] == ["RETURN"]
    assert reasons == []


def test_falls_through_true_for_empty_paragraph():
    source = """\
       IDENTIFICATION DIVISION.
       PROGRAM-ID. EMPTYPARA.

       PROCEDURE DIVISION.
       P1.
       P2.
           STOP RUN.
"""
    assert _falls_through(_paragraph(source, "P1")) is True


def test_falls_through_false_for_goback():
    source = """\
       IDENTIFICATION DIVISION.
       PROGRAM-ID. GOBACKEND.

       PROCEDURE DIVISION.
       P1.
           DISPLAY "X"
           GOBACK.
"""
    assert _falls_through(_paragraph(source, "P1")) is False


def test_falls_through_false_for_stop_run():
    source = """\
       IDENTIFICATION DIVISION.
       PROGRAM-ID. STOPRUNEND.

       PROCEDURE DIVISION.
       P1.
           DISPLAY "X"
           STOP RUN.
"""
    assert _falls_through(_paragraph(source, "P1")) is False


def test_falls_through_true_for_stop_literal():
    """STOP "MSG" only pauses for operator input and resumes -- it does
    not terminate control flow, unlike STOP RUN."""
    source = """\
       IDENTIFICATION DIVISION.
       PROGRAM-ID. STOPLITEND.

       PROCEDURE DIVISION.
       P1.
           DISPLAY "X"
           STOP "MSG".
       P2.
           DISPLAY "Y".
"""
    assert _falls_through(_paragraph(source, "P1")) is True


def test_falls_through_false_for_plain_go_to():
    source = """\
       IDENTIFICATION DIVISION.
       PROGRAM-ID. PLAINGOTOEND.

       PROCEDURE DIVISION.
       P1.
           GO TO P2.
       P2.
           STOP RUN.
"""
    assert _falls_through(_paragraph(source, "P1")) is False


def test_falls_through_true_for_computed_go_to():
    """GO TO ... DEPENDING ON falls through to the next statement when the
    subscript is out of range -- it is NOT a guaranteed unconditional
    transfer, unlike a plain single-target GO TO."""
    source = """\
       IDENTIFICATION DIVISION.
       PROGRAM-ID. COMPUTEDGOTOEND.

       DATA DIVISION.
       WORKING-STORAGE SECTION.
       01  WS-N                PIC 9 VALUE 9.

       PROCEDURE DIVISION.
       P1.
           GO TO P2 P3 DEPENDING ON WS-N.
       P2.
           STOP RUN.
       P3.
           STOP RUN.
"""
    assert _falls_through(_paragraph(source, "P1")) is True


def test_falls_through_false_for_exit_paragraph():
    source = """\
       IDENTIFICATION DIVISION.
       PROGRAM-ID. EXITPARAEND.

       PROCEDURE DIVISION.
       P1.
           DISPLAY "X"
           EXIT PARAGRAPH.
       P2.
           STOP RUN.
"""
    assert _falls_through(_paragraph(source, "P1")) is False


def test_falls_through_true_for_trailing_if():
    """Conservative: no attempt to prove every branch of a trailing IF
    terminates."""
    source = """\
       IDENTIFICATION DIVISION.
       PROGRAM-ID. TRAILINGIF.

       DATA DIVISION.
       WORKING-STORAGE SECTION.
       01  WS-FLAG             PIC X VALUE "N".

       PROCEDURE DIVISION.
       P1.
           IF WS-FLAG = "Y"
               STOP RUN
           END-IF.
       P2.
           DISPLAY "Y".
"""
    assert _falls_through(_paragraph(source, "P1")) is True


def test_go_to_fallthrough_targets_finds_paragraph_after_falling_through():
    source = """\
       IDENTIFICATION DIVISION.
       PROGRAM-ID. FALLTHRU.

       PROCEDURE DIVISION.
       0000-MAIN-PROCESS.
           PERFORM 1000-DO-WORK.

       1000-DO-WORK-ALIAS.
           GO TO 1000-DO-WORK.

       1000-DO-WORK.
           DISPLAY "WORK".

       1000-AFTER.
           STOP RUN.
"""
    program, _, _, _ = _analyze(source)
    go_to_targets = {"1000-DO-WORK"}
    hazard = _go_to_fallthrough_targets(program, go_to_targets)
    assert hazard == {"1000-AFTER": "1000-DO-WORK"}


def test_go_to_fallthrough_targets_stops_at_a_terminating_paragraph():
    """1000-DO-WORK's own STOP RUN means it never falls through --
    1000-AFTER must not be hazarded."""
    source = """\
       IDENTIFICATION DIVISION.
       PROGRAM-ID. NOFALLTHRU.

       PROCEDURE DIVISION.
       0000-MAIN-PROCESS.
           PERFORM 1000-DO-WORK.

       1000-DO-WORK-ALIAS.
           GO TO 1000-DO-WORK.

       1000-DO-WORK.
           DISPLAY "WORK"
           STOP RUN.

       1000-AFTER.
           STOP RUN.
"""
    program, _, _, _ = _analyze(source)
    go_to_targets = {"1000-DO-WORK"}
    hazard = _go_to_fallthrough_targets(program, go_to_targets)
    assert hazard == {}


def test_go_to_fallthrough_targets_propagates_through_computed_go_to():
    source = """\
       IDENTIFICATION DIVISION.
       PROGRAM-ID. COMPUTEDCHAIN.

       DATA DIVISION.
       WORKING-STORAGE SECTION.
       01  WS-N                PIC 9 VALUE 9.

       PROCEDURE DIVISION.
       0000-MAIN-PROCESS.
           PERFORM 1000-DO-WORK.

       1000-DO-WORK-ALIAS.
           GO TO 1000-DO-WORK.

       1000-DO-WORK.
           GO TO 1000-A 1000-B DEPENDING ON WS-N.

       1000-A.
           DISPLAY "A".

       1000-B.
           STOP RUN.
"""
    program, _, _, _ = _analyze(source)
    go_to_targets = {"1000-DO-WORK"}
    hazard = _go_to_fallthrough_targets(program, go_to_targets)
    # 1000-DO-WORK's own computed GO TO does not stop fall-through, so
    # BOTH 1000-A (falls through) and 1000-B (terminates, chain stops
    # there) are hazarded.
    assert hazard == {"1000-A": "1000-DO-WORK", "1000-B": "1000-DO-WORK"}


def test_go_to_fallthrough_targets_seeds_from_section_first_paragraph():
    source = """\
       IDENTIFICATION DIVISION.
       PROGRAM-ID. SECTIONFALLTHRU.

       PROCEDURE DIVISION.
       0000-MAIN-PROCESS.
           PERFORM 1000-SECTION.

       1000-SECTION-ALIAS.
           GO TO 1000-SECTION.

       1000-SECTION SECTION.
       1000-FIRST.
           DISPLAY "FIRST".
       1000-SECOND.
           DISPLAY "SECOND".

       1000-AFTER.
           STOP RUN.
"""
    program, _, _, _ = _analyze(source)
    go_to_targets = {"1000-SECTION"}
    hazard = _go_to_fallthrough_targets(program, go_to_targets)
    assert hazard == {
        "1000-SECOND": "1000-SECTION",
        "1000-AFTER": "1000-SECTION",
    }


def test_go_to_reachable_terminator_refuses():
    """The terminator's OWN paragraph (1000-DO-WORK) is a GO TO target,
    reached from perform_target via a plain, otherwise-safe PERFORM."""
    program, surface, scope_map, lines = _analyze(GO_TO_OWN_PARAGRAPH_UNSAFE_SOURCE)
    plans, reasons = find_terminator_plans(surface, program, _suite(), scope_map, lines)
    assert [p.exit_kind for p in plans] == ["RETURN"]
    assert reasons == []


def test_go_to_target_refuses_even_when_a_different_case_uses_it_safely():
    """1000-DO-WORK is safely PERFORM-reachable from case "safe", but it is
    ALSO a GO TO target somewhere in the program (via 1000-DO-WORK-ALIAS) --
    per the design doc this refuses unconditionally, not just for the case
    that actually takes the GO TO path."""
    program, surface, scope_map, lines = _analyze(GO_TO_UNSAFE_SOURCE)
    suite = MockTestSuite(
        name="S",
        test_cases=[MockTestCase(name="safe", perform_target="0000-MAIN-PROCESS")],
    )
    plans, reasons = find_terminator_plans(surface, program, suite, scope_map, lines)
    assert [p.exit_kind for p in plans] == ["RETURN"]
    assert reasons == []


GO_TO_FALLTHROUGH_UNSAFE_SOURCE = """\
       IDENTIFICATION DIVISION.
       PROGRAM-ID. GOTOFALLUNSAFE.

       PROCEDURE DIVISION.
       0000-MAIN-PROCESS.
           PERFORM 1000-DO-WORK.

       1000-DO-WORK-ALIAS.
           GO TO 1000-DO-WORK.

       1000-DO-WORK.
           DISPLAY "WORK".

       1000-AFTER.
           STOP RUN.
"""


GO_TO_FALLTHROUGH_TERMINATES_SOURCE = """\
       IDENTIFICATION DIVISION.
       PROGRAM-ID. GOTONOFALL.

       PROCEDURE DIVISION.
       0000-MAIN-PROCESS.
           PERFORM 1000-DO-WORK.

       1000-DO-WORK-ALIAS.
           GO TO 1000-DO-WORK.

       1000-DO-WORK.
           DISPLAY "WORK"
           STOP RUN.

       1000-AFTER.
           STOP RUN.
"""


GO_TO_FALLTHROUGH_CHAIN_UNSAFE_SOURCE = """\
       IDENTIFICATION DIVISION.
       PROGRAM-ID. GOTOFALLCHAIN.

       PROCEDURE DIVISION.
       0000-MAIN-PROCESS.
           PERFORM 1000-WRAPPER.

       1000-WRAPPER.
           PERFORM 1000-MIDDLE
           STOP RUN.

       1000-GOTO-SOURCE.
           GO TO 1000-EARLY.

       1000-EARLY.
           DISPLAY "EARLY".

       1000-MIDDLE.
           DISPLAY "MIDDLE".
"""


def test_go_to_fallthrough_terminator_refuses():
    """1000-AFTER's STOP RUN is never itself a GO TO target -- it's only
    reachable because 1000-DO-WORK (a GO TO target) falls through into
    it. Case "main" reaches the program the ordinary way; case "after"
    targets 1000-AFTER directly, mirroring the real danger this guards
    against: a *different* test case's own, otherwise-legitimate
    perform_target sharing a physical terminator that another part of the
    program can reach only through this unmodeled GO-TO-fallthrough path.
    Without this guard, case "after" would see 1000-AFTER as trivially
    safe (it's directly its own perform_target) and neutralize it."""
    program, surface, scope_map, lines = _analyze(GO_TO_FALLTHROUGH_UNSAFE_SOURCE)
    suite = MockTestSuite(
        name="S",
        test_cases=[
            MockTestCase(name="main", perform_target="0000-MAIN-PROCESS"),
            MockTestCase(name="after", perform_target="1000-AFTER"),
        ],
    )
    plans, reasons = find_terminator_plans(surface, program, suite, scope_map, lines)
    assert [p.exit_kind for p in plans] == ["RETURN"]
    assert reasons == []


def test_go_to_fallthrough_does_not_refuse_when_target_terminates():
    """Negative control: 1000-DO-WORK's own STOP RUN means it never falls
    through, so 1000-AFTER's separate terminator is unaffected by the new
    fallthrough check and is still accepted as safe -- no false-positive
    refusal from over-eager hazard propagation. 1000-DO-WORK's own
    terminator still refuses, but via the pre-existing direct-GO-TO-target
    check, not the new fallthrough one."""
    program, surface, scope_map, lines = _analyze(GO_TO_FALLTHROUGH_TERMINATES_SOURCE)
    suite = MockTestSuite(
        name="S",
        test_cases=[
            MockTestCase(name="main", perform_target="0000-MAIN-PROCESS"),
            MockTestCase(name="after", perform_target="1000-AFTER"),
        ],
    )
    plans, reasons = find_terminator_plans(surface, program, suite, scope_map, lines)
    by_paragraph = {p.site.paragraph_name: p.exit_kind for p in plans}
    assert by_paragraph["1000-AFTER"] != "RETURN"
    # 1000-DO-WORK's own STOP RUN (a GO TO target) GOBACKs to the test.
    assert by_paragraph["1000-DO-WORK"] == "RETURN"
    assert reasons == []


def test_go_to_fallthrough_chain_paragraph_refuses():
    """The terminator itself (STOP RUN in 1000-WRAPPER) has no problem on
    its own -- the hazard is that 1000-MIDDLE, a legitimate chain_performs
    member (PERFORMed by 1000-WRAPPER), is ALSO reached by falling through
    past 1000-EARLY (a GO TO target). Mirrors
    test_go_to_target_refuses_even_when_a_different_case_uses_it_safely's
    chain-level shape but for the fallthrough hazard instead of a direct
    GO TO target."""
    program, surface, scope_map, lines = _analyze(GO_TO_FALLTHROUGH_CHAIN_UNSAFE_SOURCE)
    plans, reasons = find_terminator_plans(surface, program, _suite(), scope_map, lines)
    assert [p.exit_kind for p in plans] == ["RETURN"]
    assert reasons == []
