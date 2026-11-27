"""Refusal gate, per-case checks: reachable calls, file I/O, EXEC, PERFORM THRU ranges and nested mock targets."""

from lucille.mock.analysis.mock_surface import analyze
from lucille.mock.analysis.refusal import _expand_thru_range, check_test_case
from tests.cobol._builders import FAIL_FAST, parse
from tests.mock.unit.refusal._helpers import _case, _result

# File I/O source: mirrors tests/unit/test_mock_surface.py's proven-parseable
# SELECT/FD shape so READ-AN-ORDER is flagged in surface.file_io_paragraphs.
FILE_IO_SOURCE = """\
       IDENTIFICATION DIVISION.
       PROGRAM-ID. FILESAMP.

       ENVIRONMENT DIVISION.
       INPUT-OUTPUT SECTION.
       FILE-CONTROL.
           SELECT ORDER-FILE ASSIGN TO "ORDERS"
               ORGANIZATION IS LINE SEQUENTIAL.

       DATA DIVISION.
       FILE SECTION.
       FD  ORDER-FILE.
       01  ORDER-RECORD       PIC X(11).

       WORKING-STORAGE SECTION.
       01  WS-AMOUNT          PIC 9(5)V99.

       PROCEDURE DIVISION.
       READ-AN-ORDER.
           READ ORDER-FILE
               AT END DISPLAY "EOF"
           END-READ.

       CALLS-READ-AN-ORDER.
           PERFORM READ-AN-ORDER.
"""


# EXEC SQL source: mirrors tests/unit/test_mock_surface.py's EXEC_SOURCE shape
# so RUN-SQL is flagged in surface.exec_paragraphs.
EXEC_SOURCE = """\
       IDENTIFICATION DIVISION.
       PROGRAM-ID. EXECSAMP.

       DATA DIVISION.
       WORKING-STORAGE SECTION.
       01  WS-CUST-ID         PIC 9(5).

       PROCEDURE DIVISION.
       RUN-SQL.
           EXEC SQL
               SELECT CUST_ID INTO :WS-CUST-ID FROM CUSTOMERS
           END-EXEC.

       CALLS-RUN-SQL.
           PERFORM RUN-SQL.
"""


# Three-level PERFORM chain (A -> B -> C) with the dangerous construct only
# in C, to prove the BFS chains through a pass-through paragraph rather than
# only checking direct PERFORM targets.
CHAIN_SOURCE = """\
       IDENTIFICATION DIVISION.
       PROGRAM-ID. CHAINSAMP.

       DATA DIVISION.
       WORKING-STORAGE SECTION.
       01  WS-PGM-NAME        PIC X(8) VALUE "DISCRATE".
       01  WS-AMOUNT          PIC 9(5)V99.

       PROCEDURE DIVISION.
       PARAGRAPH-A.
           PERFORM PARAGRAPH-B.

       PARAGRAPH-B.
           PERFORM PARAGRAPH-C.

       PARAGRAPH-C.
           CALL WS-PGM-NAME USING WS-AMOUNT.
"""


# The finding's own repro: WRAPPER-PARAGRAPH's PERFORM to DYNAMIC-PARAGRAPH
# is nested inside an IF, not top-level. A BFS that only reads
# paragraph.statements (flat) never sees this PERFORM and wrongly reports
# DYNAMIC-PARAGRAPH's dynamic CALL as unreachable.
NESTED_IF_SOURCE = """\
       IDENTIFICATION DIVISION.
       PROGRAM-ID. NESTEDIF.

       DATA DIVISION.
       WORKING-STORAGE SECTION.
       01  WS-PGM-NAME        PIC X(8) VALUE "DISCRATE".
       01  WS-AMOUNT          PIC 9(5)V99.
       01  WS-FLAG            PIC X VALUE "Y".

       PROCEDURE DIVISION.
       DYNAMIC-PARAGRAPH.
           CALL WS-PGM-NAME USING WS-AMOUNT.

       WRAPPER-PARAGRAPH.
           IF WS-FLAG = "Y"
               PERFORM DYNAMIC-PARAGRAPH
           END-IF.
"""


# A CALL nested inside an IF ... END-IF, reachable from START-HERE. Mirrors
# test_mock_surface.py's NESTED_SOURCE CALL-INSIDE-IF shape. Used to prove
# refusal.py refuses a MOCK CALL whose only matching site is nested (the
# splicer cannot safely determine the nested statement's replacement span,
# since lucille.cobol has no location data for END-IF/END-EVALUATE).
NESTED_CALL_SOURCE = """\
       IDENTIFICATION DIVISION.
       PROGRAM-ID. NESTEDCALL.

       DATA DIVISION.
       WORKING-STORAGE SECTION.
       01  WS-FLAG            PIC X VALUE "Y".
       01  WS-AMOUNT          PIC 9(5)V99.
       01  WS-RATE            PIC 9V99.

       PROCEDURE DIVISION.
       START-HERE.
           IF WS-FLAG = "Y"
               CALL "DISCRATE" USING WS-AMOUNT WS-RATE
           END-IF.
"""


# Same shape as NESTED_CALL_SOURCE but the CALL "DISCRATE" is top-level, not
# nested inside the IF -- used as the over-refusal regression guard (Step 7):
# a top-level MOCK CALL for the same call name must NOT trigger
# UNSUPPORTED_NESTED_CALL_TARGET.
TOP_LEVEL_CALL_SOURCE = """\
       IDENTIFICATION DIVISION.
       PROGRAM-ID. TOPLEVEL.

       DATA DIVISION.
       WORKING-STORAGE SECTION.
       01  WS-FLAG            PIC X VALUE "Y".
       01  WS-AMOUNT          PIC 9(5)V99.
       01  WS-RATE            PIC 9V99.

       PROCEDURE DIVISION.
       START-HERE.
           CALL "DISCRATE" USING WS-AMOUNT WS-RATE.
           IF WS-FLAG = "Y"
               DISPLAY "NOOP"
           END-IF.
"""


# Same call name ("DISCRATE") appears BOTH top-level AND nested inside an IF
# in the same reachable paragraph. Per the brief's design note: this must
# still refuse, since the splicer would attempt to splice every matching
# site for that name, including the unsafe nested one -- partial safety
# (only the top-level site being splicable) isn't good enough.
MIXED_CALL_SOURCE = """\
       IDENTIFICATION DIVISION.
       PROGRAM-ID. MIXEDCALL.

       DATA DIVISION.
       WORKING-STORAGE SECTION.
       01  WS-FLAG            PIC X VALUE "Y".
       01  WS-AMOUNT          PIC 9(5)V99.
       01  WS-RATE            PIC 9V99.

       PROCEDURE DIVISION.
       START-HERE.
           CALL "DISCRATE" USING WS-AMOUNT WS-RATE.
           IF WS-FLAG = "Y"
               CALL "DISCRATE" USING WS-AMOUNT WS-RATE
           END-IF.
"""


# One paragraph with TWO different static CALLs. Used to prove the reverse
# of UNMATCHED_MOCK: a reachable static CALL that the .cut simply never
# mocks must be refused too, since an unmocked CALL has nowhere to link
# (the called program's real source is never part of this compilation unit).
TWO_CALL_SOURCE = """\
       IDENTIFICATION DIVISION.
       PROGRAM-ID. TWOCALL.

       DATA DIVISION.
       WORKING-STORAGE SECTION.
       01  WS-AMOUNT          PIC 9(5)V99.
       01  WS-RATE            PIC 9V99.

       PROCEDURE DIVISION.
       START-HERE.
           CALL "DISCRATE" USING WS-AMOUNT WS-RATE.
           CALL "TAXCALC" USING WS-AMOUNT WS-RATE.
"""


# PERFORM ... THRU reachable from START-HERE: the RANGE-START..RANGE-END
# range is expanded in source order, so the CALL in RANGE-MID (a range
# member never PERFORMed directly) and the CALL in HELPER-PARA (reached
# via RANGE-MID's own nested single-member THRU) are both reachable; the
# in-range GO TO RANGE-END is covered positionally. RANGE-MID's
# "PERFORM ... THRU <x>." sentence followed by another statement is the
# (verified) layout that makes lucille.cobol emit an empty phantom "."
# paragraph INSIDE the outer range -- expansion must tolerate phantom
# members.
PERFORM_THRU_SOURCE = """\
       IDENTIFICATION DIVISION.
       PROGRAM-ID. THRUSAMP.

       DATA DIVISION.
       WORKING-STORAGE SECTION.
       01  WS-AMOUNT          PIC 9(5)V99.

       PROCEDURE DIVISION.
       START-HERE.
           PERFORM RANGE-START THRU RANGE-END.
           STOP RUN.

       RANGE-START.
           DISPLAY "START".

       RANGE-MID.
           PERFORM HELPER-PARA THRU HELPER-PARA.
           CALL "MIDCALL" USING WS-AMOUNT.
           GO TO RANGE-END.

       RANGE-END.
           DISPLAY "END".

       HELPER-PARA.
           CALL "HELPCALL" USING WS-AMOUNT.
"""


# Degenerate ranges: endpoints reversed in source order / endpoint that
# does not exist. Both must refuse fail-closed, never best-effort.
BACKWARDS_THRU_SOURCE = PERFORM_THRU_SOURCE.replace(
    "PERFORM RANGE-START THRU RANGE-END.", "PERFORM RANGE-END THRU RANGE-START."
)


MISSING_THRU_SOURCE = PERFORM_THRU_SOURCE.replace(
    "PERFORM RANGE-START THRU RANGE-END.", "PERFORM RANGE-START THRU NO-SUCH-PARA."
)


# Duplicate endpoint name across two sections: the range is ambiguous.
DUP_THRU_SOURCE = """\
       IDENTIFICATION DIVISION.
       PROGRAM-ID. DUPSAMP.

       PROCEDURE DIVISION.
       MAIN SECTION.
       START-HERE.
           PERFORM DUP-PARA THRU LAST-PARA.
           STOP RUN.

       WORK-A SECTION.
       DUP-PARA.
           DISPLAY "A".

       WORK-B SECTION.
       DUP-PARA.
           DISPLAY "B".

       LAST-PARA.
           DISPLAY "Z".
"""


# SAFE-PARAGRAPH's static CALL "DISCRATE" in isolation: no other paragraph
# anywhere in the program shares its key. Contrast with SOURCE above, where
# the SAME literal key also matches the unspliceable nested CALL inside
# SIZE-ERROR-PARAGRAPH's ON SIZE ERROR clause -- a paragraph SAFE-PARAGRAPH
# itself never reaches, exercised by
# test_per_case_check_refuses_nested_mock_target_matched_program_wide below.
ISOLATED_CALL_SOURCE = """\
       IDENTIFICATION DIVISION.
       PROGRAM-ID. ISOLATED.

       DATA DIVISION.
       WORKING-STORAGE SECTION.
       01  WS-AMOUNT          PIC 9(5)V99.
       01  WS-RATE            PIC 9V99.

       PROCEDURE DIVISION.
       SAFE-PARAGRAPH.
           CALL "DISCRATE" USING WS-AMOUNT WS-RATE.
"""


def _isolated_call_result():
    result = parse(ISOLATED_CALL_SOURCE, recovery=FAIL_FAST, filename="isolated.cbl")
    assert result.success, result.errors
    return result


def _file_io_result():
    result = parse(FILE_IO_SOURCE, recovery=FAIL_FAST, filename="filesamp.cbl")
    assert result.success, result.errors
    return result


def _exec_result():
    result = parse(EXEC_SOURCE, recovery=FAIL_FAST, filename="execsamp.cbl")
    assert result.success, result.errors
    return result


def _chain_result():
    result = parse(CHAIN_SOURCE, recovery=FAIL_FAST, filename="chainsamp.cbl")
    assert result.success, result.errors
    return result


def _nested_if_result():
    result = parse(NESTED_IF_SOURCE, recovery=FAIL_FAST, filename="nestedif.cbl")
    assert result.success, result.errors
    return result


def _perform_thru_result():
    result = parse(PERFORM_THRU_SOURCE, recovery=FAIL_FAST, filename="thrusamp.cbl")
    assert result.success, result.errors
    return result


def _nested_call_result():
    result = parse(NESTED_CALL_SOURCE, recovery=FAIL_FAST, filename="nestedcall.cbl")
    assert result.success, result.errors
    return result


def _top_level_call_result():
    result = parse(TOP_LEVEL_CALL_SOURCE, recovery=FAIL_FAST, filename="toplevel.cbl")
    assert result.success, result.errors
    return result


def _mixed_call_result():
    result = parse(MIXED_CALL_SOURCE, recovery=FAIL_FAST, filename="mixedcall.cbl")
    assert result.success, result.errors
    return result


def _two_call_result():
    result = parse(TWO_CALL_SOURCE, recovery=FAIL_FAST, filename="twocall.cbl")
    assert result.success, result.errors
    return result


def test_per_case_check_allows_static_call_only_paragraph():
    result = _isolated_call_result()
    surface = analyze(result.ast)
    reasons = check_test_case(
        surface, result.ast, _case("SAFE-PARAGRAPH", call_names={"DISCRATE"})
    )
    assert reasons == []


def test_per_case_check_refuses_nested_mock_target_matched_program_wide():
    """Whole-program mismatch, same bug class as AMBIGUOUS_MOCK's CLI-level
    regression in test_cli.py: SAFE-PARAGRAPH's own reachable CALL
    "DISCRATE" is a clean top-level site, but the same key also matches the
    unspliceable CALL "DISCRATE" nested inside SIZE-ERROR-PARAGRAPH's ON
    SIZE ERROR clause elsewhere in the program -- a paragraph this case's
    own PERFORM target never reaches. orchestrator.splice_program matches
    directives to sites by category+key alone, with no reachability filter
    (see splice_program's `mocked = any(...)` check), so that nested site
    would still get spliced -- and orchestrator's own defensive "the
    refusal gate should have refused it" check would raise -- if
    check_test_case did not also check sites program-wide."""
    result = _result()
    surface = analyze(result.ast)
    reasons = check_test_case(
        surface, result.ast, _case("SAFE-PARAGRAPH", call_names={"DISCRATE"})
    )
    assert any(r.code == "UNSUPPORTED_NESTED_MOCK_TARGET" for r in reasons)


def test_per_case_check_refuses_unmocked_dynamic_call():
    """Identifier-carrying dynamic CALLs are mockable since the 2026-07-06
    dynamic-call design; reachable-but-unmocked ones refuse UNMOCKED_CALL
    like any other unmocked call."""
    result = _result()
    surface = analyze(result.ast)
    reasons = check_test_case(
        surface, result.ast, _case("DYNAMIC-PARAGRAPH", call_names=())
    )
    assert any(r.code == "UNMOCKED_CALL" for r in reasons)


def test_per_case_check_refuses_unmocked_call_nested_in_on_size_error():
    """A CALL nested inside an arithmetic statement's ON SIZE ERROR clause
    must refuse UNMOCKED_CALL exactly like one nested inside an IF -- this
    is the confirmed fix for the 2026-08-10 audit's Finding 1: before
    "on_size_error"/"not_on_size_error" were added to mock_surface.py's
    _NESTED_STATEMENT_ATTRS (the old private list; nested bodies now come from
    iter_clause_bodies), this call was invisible to the analysis layer
    entirely and the test case passed silently with an unmocked boundary."""
    result = _result()
    surface = analyze(result.ast)
    reasons = check_test_case(
        surface, result.ast, _case("SIZE-ERROR-PARAGRAPH", call_names=())
    )
    assert any(r.code == "UNMOCKED_CALL" for r in reasons)


def test_per_case_check_refuses_mocking_call_nested_in_on_size_error():
    """Mirrors test_per_case_check_refuses_mock_call_targeting_nested_call_site:
    now that the CALL is visible to the analysis layer at all (this fix),
    lucille mock correctly falls back to the same fail-closed treatment as any
    other unsplicable nested clause body (IF/EVALUATE/...) rather than
    silently allowing a splice lucille.cobol gives no location data for."""
    result = _result()
    surface = analyze(result.ast)
    reasons = check_test_case(
        surface, result.ast, _case("SIZE-ERROR-PARAGRAPH", call_names={"DISCRATE"})
    )
    assert any(r.code == "UNSUPPORTED_NESTED_MOCK_TARGET" for r in reasons)


def test_per_case_check_follows_perform_to_find_dynamic_call():
    result = _result()
    surface = analyze(result.ast)
    reasons = check_test_case(
        surface, result.ast, _case("WRAPPER-PARAGRAPH", call_names=())
    )
    assert any(r.code == "UNMOCKED_CALL" for r in reasons)


def test_per_case_check_refuses_unmatched_mock_call():
    result = _result()
    surface = analyze(result.ast)
    reasons = check_test_case(
        surface, result.ast, _case("SAFE-PARAGRAPH", call_names={"SOME-OTHER-PROGRAM"})
    )
    assert any(r.code == "UNMATCHED_MOCK" for r in reasons)


def test_per_case_check_refuses_reachable_file_io():
    result = _file_io_result()
    surface = analyze(result.ast)
    reasons = check_test_case(
        surface, result.ast, _case("CALLS-READ-AN-ORDER", call_names=())
    )
    assert any(r.code == "UNMOCKED_FILE_OP" for r in reasons)


def test_per_case_check_refuses_reachable_exec_sql():
    result = _exec_result()
    surface = analyze(result.ast)
    reasons = check_test_case(
        surface, result.ast, _case("CALLS-RUN-SQL", call_names=())
    )
    assert any(r.code == "UNMOCKED_SQL" for r in reasons)


def test_per_case_check_follows_multi_hop_perform_chain_to_dynamic_call():
    """A performs B performs C, with the dynamic CALL only in C. The BFS
    must chain through the pass-through paragraph B, not just check A's
    direct PERFORM targets."""
    result = _chain_result()
    surface = analyze(result.ast)
    reasons = check_test_case(surface, result.ast, _case("PARAGRAPH-A", call_names=()))
    assert any(r.code == "UNMOCKED_CALL" for r in reasons)


def test_per_case_check_finds_perform_nested_inside_if_to_dynamic_call():
    """Regression for the Task 6 Critical finding: WRAPPER-PARAGRAPH's
    PERFORM DYNAMIC-PARAGRAPH is nested inside an IF, not a top-level
    statement. A BFS that only reads paragraph.statements flatly would miss
    this PERFORM entirely and wrongly report zero refusal reasons even
    though the dynamic CALL is genuinely reachable."""
    result = _nested_if_result()
    surface = analyze(result.ast)
    reasons = check_test_case(
        surface, result.ast, _case("WRAPPER-PARAGRAPH", call_names=())
    )
    assert any(r.code == "UNMOCKED_CALL" for r in reasons)


def test_per_case_check_expands_perform_thru_range():
    """The THRU range is expanded in source order: both the CALL in a
    mid-range paragraph and the CALL reached transitively from it are
    reachable -- unmocked they surface UNMOCKED_CALL, mocked the case is
    clean. UNSUPPORTED_PERFORM_THRU no longer fires for a well-formed
    range."""
    result = _perform_thru_result()
    surface = analyze(result.ast)
    reasons = check_test_case(surface, result.ast, _case("START-HERE", call_names=()))
    codes = [r.code for r in reasons]
    assert "UNSUPPORTED_PERFORM_THRU" not in codes
    assert codes.count("UNMOCKED_CALL") == 2

    reasons = check_test_case(
        surface,
        result.ast,
        _case("START-HERE", call_names=("MIDCALL", "HELPCALL")),
    )
    assert reasons == []


def test_per_case_check_refuses_backwards_thru_range():
    result = parse(BACKWARDS_THRU_SOURCE, recovery=FAIL_FAST, filename="backthru.cbl")
    assert result.success, result.errors
    surface = analyze(result.ast)
    reasons = check_test_case(surface, result.ast, _case("START-HERE", call_names=()))
    thru = [r for r in reasons if r.code == "UNSUPPORTED_PERFORM_THRU"]
    assert len(thru) == 1
    assert "backwards" in thru[0].message


def test_per_case_check_refuses_missing_thru_endpoint():
    result = parse(MISSING_THRU_SOURCE, recovery=FAIL_FAST, filename="missthru.cbl")
    assert result.success, result.errors
    surface = analyze(result.ast)
    reasons = check_test_case(surface, result.ast, _case("START-HERE", call_names=()))
    thru = [r for r in reasons if r.code == "UNSUPPORTED_PERFORM_THRU"]
    assert len(thru) == 1
    assert "NO-SUCH-PARA" in thru[0].message


def test_per_case_check_refuses_ambiguous_thru_endpoint():
    result = parse(DUP_THRU_SOURCE, recovery=FAIL_FAST, filename="dupthru.cbl")
    assert result.success, result.errors
    surface = analyze(result.ast)
    reasons = check_test_case(surface, result.ast, _case("START-HERE", call_names=()))
    thru = [r for r in reasons if r.code == "UNSUPPORTED_PERFORM_THRU"]
    assert len(thru) == 1
    assert "DUP-PARA" in thru[0].message


def test_per_case_check_seeds_driver_side_thru_range():
    """A .cut `PERFORM RANGE-START THRU RANGE-END` seeds reachability with
    the whole range even though no in-program PERFORM points at it."""
    result = _perform_thru_result()
    surface = analyze(result.ast)
    case = _case(
        "RANGE-START", call_names=("MIDCALL", "HELPCALL"), perform_thru="RANGE-END"
    )
    assert check_test_case(surface, result.ast, case) == []

    unmocked = _case("RANGE-START", call_names=(), perform_thru="RANGE-END")
    codes = [r.code for r in check_test_case(surface, result.ast, unmocked)]
    assert codes.count("UNMOCKED_CALL") == 2


def test_per_case_check_unknown_driver_side_thru_endpoint():
    result = _perform_thru_result()
    surface = analyze(result.ast)
    case = _case("RANGE-START", call_names=(), perform_thru="NO-SUCH-PARA")
    reasons = check_test_case(surface, result.ast, case)
    assert any(r.code == "UNKNOWN_PARAGRAPH" for r in reasons)


# Three sections in source order; the middle one holds an unmocked CALL.
# A .cut `PERFORM ENTRY-SEC THRU CLEANUP-SEC` really executes all three by
# fall-through under GnuCOBOL (the spliced driver emits the literal
# PERFORM ... THRU), so the refusal gate must never model less than that.
SECTION_THRU_SOURCE = """\
       IDENTIFICATION DIVISION.
       PROGRAM-ID. SECTHRU.

       DATA DIVISION.
       WORKING-STORAGE SECTION.
       01  WS-RESULT          PIC X(10).

       PROCEDURE DIVISION.
       ENTRY-SEC SECTION.
       ENTRY-PARA.
           MOVE "START" TO WS-RESULT.

       MIDDLE-SEC SECTION.
       MIDDLE-PARA.
           CALL "AUDITPGM" USING WS-RESULT.

       CLEANUP-SEC SECTION.
       CLEANUP-PARA.
           MOVE "DONE" TO WS-RESULT.
"""


def test_per_case_check_refuses_section_seeded_driver_side_thru():
    """2026-08-12 audit Finding 2: the driver-side THRU seed was guarded by
    `start in by_name` -- built from paragraphs only -- so a test case's
    own PERFORM naming a SECTION as its start silently skipped both the
    range expansion and its fail-closed refusal, dropping `thru` entirely.
    MIDDLE-SEC's unmocked CALL (really executed by the compiled driver's
    fall-through) then produced a clean pass. The gate must refuse loudly
    whenever either driver-side THRU endpoint names a section."""
    result = parse(SECTION_THRU_SOURCE, recovery=FAIL_FAST, filename="secthru.cbl")
    assert result.success, result.errors
    surface = analyze(result.ast)
    case = _case("ENTRY-SEC", call_names=(), perform_thru="CLEANUP-SEC")
    reasons = check_test_case(surface, result.ast, case)
    thru = [r for r in reasons if r.code == "UNSUPPORTED_PERFORM_THRU"]
    assert len(thru) == 1
    assert "SECTION" in thru[0].message


def test_per_case_check_refuses_section_named_driver_side_thru_endpoint():
    """Companion to the seed-side check: a paragraph-named start whose THRU
    endpoint names a SECTION must also refuse with the section-specific
    message, not the misleading 'not found in PROCEDURE DIVISION' one
    (the section exists -- it is just not a paragraph)."""
    result = parse(SECTION_THRU_SOURCE, recovery=FAIL_FAST, filename="secthru.cbl")
    assert result.success, result.errors
    surface = analyze(result.ast)
    case = _case("ENTRY-PARA", call_names=(), perform_thru="CLEANUP-SEC")
    reasons = check_test_case(surface, result.ast, case)
    thru = [r for r in reasons if r.code == "UNSUPPORTED_PERFORM_THRU"]
    assert len(thru) == 1
    assert "SECTION" in thru[0].message


def test_per_case_check_section_target_without_thru_still_allowed():
    """Guard against over-refusing: PERFORMing a section with no THRU is
    long-supported (the BFS expands its members) and must stay allowed --
    the new refusal is scoped to THRU ranges only. MIDDLE-SEC is not
    reached from ENTRY-SEC without the THRU, so no mock is needed."""
    result = parse(SECTION_THRU_SOURCE, recovery=FAIL_FAST, filename="secthru.cbl")
    assert result.success, result.errors
    surface = analyze(result.ast)
    case = _case("ENTRY-SEC", call_names=())
    assert check_test_case(surface, result.ast, case) == []


def test_expand_thru_range_refuses_unverifiable_order():
    """The runtime source-order guarantee: when ordering could not be
    verified (`ordered is None`, a parser-regression guard no real program
    triggers), expansion refuses instead of guessing."""
    members, problem = _expand_thru_range(None, "A", "B", "paragraph 'X'")
    assert members == []
    assert problem.code == "UNSUPPORTED_PERFORM_THRU"
    assert "source order" in problem.message


def test_per_case_check_refuses_mock_call_targeting_nested_call_site():
    """A MOCK CALL "DISCRATE" whose only matching CALL site is nested inside
    an IF must be refused: the splicer cannot safely determine the nested
    statement's replacement span, since lucille.cobol has no location data for
    block terminators like END-IF (see the corrected Task 14 Step 6 design
    -- recursing the splicer into nested bodies was tried and found unsafe,
    so refusal.py refuses instead)."""
    result = _nested_call_result()
    surface = analyze(result.ast)
    reasons = check_test_case(
        surface, result.ast, _case("START-HERE", call_names={"DISCRATE"})
    )
    assert any(r.code == "UNSUPPORTED_NESTED_MOCK_TARGET" for r in reasons)


def test_per_case_check_allows_mock_call_targeting_top_level_call_site():
    """Regression guard against over-refusing: a MOCK CALL for a call name
    that only has a top-level (non-nested) matching site must NOT trigger
    UNSUPPORTED_NESTED_CALL_TARGET, even though the same paragraph also
    contains an unrelated IF block."""
    result = _top_level_call_result()
    surface = analyze(result.ast)
    reasons = check_test_case(
        surface, result.ast, _case("START-HERE", call_names={"DISCRATE"})
    )
    assert not any(r.code == "UNSUPPORTED_NESTED_MOCK_TARGET" for r in reasons)


def test_per_case_check_refuses_mock_call_with_both_top_level_and_nested_site():
    """A call name with BOTH a top-level occurrence and a nested occurrence
    (both reachable) must still refuse: the splicer would attempt to splice
    every matching site for that name, including the unsafe nested one, so
    partial safety (only the top-level site being splicable) isn't good
    enough. Guards against a naive `all(nested)` implementation that would
    wrongly allow this mixed case."""
    result = _mixed_call_result()
    surface = analyze(result.ast)
    reasons = check_test_case(
        surface, result.ast, _case("START-HERE", call_names={"DISCRATE"})
    )
    assert any(r.code == "UNSUPPORTED_NESTED_MOCK_TARGET" for r in reasons)


def test_per_case_check_refuses_reachable_static_call_left_unmocked():
    """A paragraph with two static CALLs, mocking only one: the other CALL
    is reachable but has nowhere to link if left unmocked (the called
    program's real source is never part of this compilation unit), so it
    must be refused with UNMOCKED_CALL rather than crashing at compile/link
    time."""
    result = _two_call_result()
    surface = analyze(result.ast)
    reasons = check_test_case(
        surface, result.ast, _case("START-HERE", call_names={"DISCRATE"})
    )
    unmocked = [r for r in reasons if r.code == "UNMOCKED_CALL"]
    assert len(unmocked) == 1
    assert "TAXCALC" in unmocked[0].message


def test_per_case_check_allows_when_every_reachable_static_call_is_mocked():
    """Regression guard against over-refusing: when every reachable static
    CALL site is mocked, UNMOCKED_CALL must not fire."""
    result = _two_call_result()
    surface = analyze(result.ast)
    reasons = check_test_case(
        surface, result.ast, _case("START-HERE", call_names={"DISCRATE", "TAXCALC"})
    )
    assert not any(r.code == "UNMOCKED_CALL" for r in reasons)


def test_per_case_check_unmocked_nested_call_gets_only_unmocked_call_code():
    """A reachable static call that's both nested AND unmocked should get
    only UNMOCKED_CALL, not UNSUPPORTED_NESTED_CALL_TARGET -- that check
    only fires when the name IS in mocked_call_names (catches 'tried to mock
    a nested site'); this catches the separate case of 'didn't even try'."""
    result = _nested_call_result()
    surface = analyze(result.ast)
    reasons = check_test_case(surface, result.ast, _case("START-HERE", call_names=()))
    assert any(r.code == "UNMOCKED_CALL" for r in reasons)
    assert not any(r.code == "UNSUPPORTED_NESTED_MOCK_TARGET" for r in reasons)
