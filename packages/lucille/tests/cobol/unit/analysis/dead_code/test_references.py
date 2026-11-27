"""Dead code analysis: SORT/MERGE THRU, ALTER, ENTRY and fall-through references."""

from lucille.cobol.analysis.dead_code import DeadCodeAnalyzer
from lucille.cobol.analysis.program_flow import ProgramFlowAnalyzer
from lucille.cobol.models.ast_base import SourceLocation
from lucille.cobol.models.statements.call import EntryStatement
from lucille.cobol.models.statements.control import PerformStatement, StopStatement
from lucille.cobol.models.statements.misc import (
    AlterStatement,
    ContinueStatement,
    ExitStatement,
    GobackStatement,
    MergeStatement,
    SortStatement,
)
from tests.cobol._builders import FAIL_FAST, parse
from tests.cobol.unit.analysis.dead_code._helpers import (
    _alter,
    _continue,
    _goto,
    _goto_depending,
    _make_program,
    _perform,
    _stop_run,
)


def _entry(name: str) -> EntryStatement:
    stmt = EntryStatement(SourceLocation(1, 12))
    stmt.set_entry_name(name)
    return stmt


# ---------------------------------------------------------------------------
# _collect_sort_refs with INPUT/OUTPUT PROCEDURE THRU
# ---------------------------------------------------------------------------


def _sort_stmt(
    input_proc: str | None = None,
    input_thru: str | None = None,
    output_proc: str | None = None,
    output_thru: str | None = None,
) -> SortStatement:
    loc = SourceLocation(1, 12)
    stmt = SortStatement(loc)
    stmt.set_file_name("FILE-SORT")
    if input_proc:
        stmt.set_input_procedure(input_proc, input_thru)
    if output_proc:
        stmt.set_output_procedure(output_proc, output_thru)
    return stmt


def _merge_stmt(
    output_proc: str | None = None,
    output_thru: str | None = None,
) -> MergeStatement:
    loc = SourceLocation(1, 12)
    stmt = MergeStatement(loc)
    stmt.set_file_name("FILE-MERGE")
    if output_proc:
        stmt.set_output_procedure(output_proc, output_thru)
    return stmt


class TestSortMergeThruReferences:
    def test_sort_input_procedure_thru_marks_range(self) -> None:
        """IN-END ends with STOP RUN so it doesn't fall through into
        DEAD-PARA."""
        prog = _make_program(
            paragraphs=[
                ("MAIN", [_sort_stmt(input_proc="IN-START", input_thru="IN-END")]),
                ("IN-START", [ContinueStatement(SourceLocation(1, 12))]),
                ("IN-MIDDLE", [ContinueStatement(SourceLocation(1, 12))]),
                ("IN-END", [_stop_run()]),
                ("DEAD-PARA", [ContinueStatement(SourceLocation(1, 12))]),
            ]
        )
        report = DeadCodeAnalyzer().analyze(prog)
        dead = [i.name for i in report.dead_items]
        assert "IN-START" not in dead
        assert "IN-MIDDLE" not in dead
        assert "IN-END" not in dead
        assert "DEAD-PARA" in dead

    def test_sort_output_procedure_thru_marks_range(self) -> None:
        """OUT-B ends with STOP RUN so it doesn't fall through into
        ORPHAN."""
        prog = _make_program(
            paragraphs=[
                ("MAIN", [_sort_stmt(output_proc="OUT-A", output_thru="OUT-B")]),
                ("OUT-A", [ContinueStatement(SourceLocation(1, 12))]),
                ("OUT-B", [_stop_run()]),
                ("ORPHAN", [ContinueStatement(SourceLocation(1, 12))]),
            ]
        )
        report = DeadCodeAnalyzer().analyze(prog)
        dead = [i.name for i in report.dead_items]
        assert "OUT-A" not in dead
        assert "OUT-B" not in dead
        assert "ORPHAN" in dead

    def test_sort_with_both_procedures(self) -> None:
        prog = _make_program(
            paragraphs=[
                (
                    "MAIN",
                    [
                        _sort_stmt(
                            input_proc="IN-PROC",
                            input_thru="IN-END",
                            output_proc="OUT-PROC",
                            output_thru="OUT-END",
                        )
                    ],
                ),
                ("IN-PROC", [ContinueStatement(SourceLocation(1, 12))]),
                ("IN-END", [ContinueStatement(SourceLocation(1, 12))]),
                ("OUT-PROC", [ContinueStatement(SourceLocation(1, 12))]),
                ("OUT-END", [ContinueStatement(SourceLocation(1, 12))]),
            ]
        )
        report = DeadCodeAnalyzer().analyze(prog)
        dead = [i.name for i in report.dead_items]
        assert not dead  # all procedures are referenced

    def test_merge_output_procedure_thru_marks_range(self) -> None:
        """MRG-END ends with STOP RUN so it doesn't fall through into
        DEAD."""
        prog = _make_program(
            paragraphs=[
                ("MAIN", [_merge_stmt(output_proc="MRG-START", output_thru="MRG-END")]),
                ("MRG-START", [ContinueStatement(SourceLocation(1, 12))]),
                ("MRG-MID", [ContinueStatement(SourceLocation(1, 12))]),
                ("MRG-END", [_stop_run()]),
                ("DEAD", [ContinueStatement(SourceLocation(1, 12))]),
            ]
        )
        report = DeadCodeAnalyzer().analyze(prog)
        dead = [i.name for i in report.dead_items]
        assert "MRG-START" not in dead
        assert "MRG-MID" not in dead
        assert "MRG-END" not in dead
        assert "DEAD" in dead


# ---------------------------------------------------------------------------
# _mark_thru_ranges with inverted range (start > end — no-op)
# ---------------------------------------------------------------------------


class TestMarkThruRangeInverted:
    def test_inverted_thru_range_does_not_mark_procedures(self) -> None:
        # PERFORM PARA-B THRU PARA-A where B comes *after* A in source order
        # _mark_thru_ranges should be a no-op when start_index > end_index
        prog = _make_program(
            paragraphs=[
                ("MAIN", [_perform("PARA-B", thru="PARA-A")]),
                ("PARA-A", [ContinueStatement(SourceLocation(1, 12))]),
                ("PARA-B", [ContinueStatement(SourceLocation(1, 12))]),
            ]
        )
        report = DeadCodeAnalyzer().analyze(prog)
        dead = [i.name for i in report.dead_items]
        # PARA-A is directly between PARA-A and PARA-B per source order;
        # inverted range means only the direct targets (PARA-A, PARA-B) stay
        # referenced because they were named — range marking itself is skipped.
        assert "PARA-A" not in dead
        assert "PARA-B" not in dead

    def test_thru_range_with_unknown_names_is_noop(self) -> None:
        """MAIN ends with STOP RUN so it doesn't fall through into
        REAL-PARA."""
        prog = _make_program(
            paragraphs=[
                ("MAIN", [_perform("UNKNOWN-START", thru="UNKNOWN-END"), _stop_run()]),
                ("REAL-PARA", [ContinueStatement(SourceLocation(1, 12))]),
            ]
        )
        report = DeadCodeAnalyzer().analyze(prog)
        dead = [i.name for i in report.dead_items]
        assert "REAL-PARA" in dead  # not referenced at all


# ---------------------------------------------------------------------------
# _collect_alter_refs
# ---------------------------------------------------------------------------


class TestAlterReferences:
    def test_alter_marks_only_to_paragraph(self) -> None:
        """Only the ALTER's new target (to_paragraph) counts as a reference.

        The subject of the ALTER (from_paragraph) is the paragraph whose
        internal GO TO is being modified -- naming it in the ALTER is not an
        incoming jump, so it must not be protected from dead-code detection
        just because it appears there.

        MAIN and PARA-Z both end with STOP RUN so neither falls through
        (into PARA-X and DEAD respectively) -- the only thing under test is
        ALTER subject-vs-target reference tracking.
        """
        loc = SourceLocation(1, 12)
        alter = AlterStatement(loc)
        alter.add_alteration("PARA-X", "PARA-Y")
        alter.add_alteration("PARA-Y", "PARA-Z")
        prog = _make_program(
            paragraphs=[
                ("MAIN", [alter, _stop_run()]),
                ("PARA-X", [ContinueStatement(loc)]),
                ("PARA-Y", [ContinueStatement(loc)]),
                ("PARA-Z", [_stop_run()]),
                ("DEAD", [ContinueStatement(loc)]),
            ]
        )
        report = DeadCodeAnalyzer().analyze(prog)
        dead = [i.name for i in report.dead_items]
        # PARA-X is only ever named as an ALTER "from" subject -- never
        # actually jumped to -- so it is genuinely dead.
        assert "PARA-X" in dead
        assert "PARA-Y" not in dead
        assert "PARA-Z" not in dead
        assert "DEAD" in dead

    def test_alter_never_called_paragraph_is_dead(self) -> None:
        """Regression test for the specific repro: a paragraph named only as
        the ALTER subject (never PERFORMed/GONE TO) must be reported dead,
        matching ProgramFlowAnalyzer's unreachable_nodes on the same input.

        Each paragraph ends with GOBACK/STOP RUN so there is no implicit
        fall-through between paragraphs muddying reachability -- the only
        thing under test is the ALTER subject-vs-target handling.
        """
        source = """\
       IDENTIFICATION DIVISION.
       PROGRAM-ID. ALTERDEAD.
       PROCEDURE DIVISION.
       MAIN-LOGIC.
           ALTER NEVER-CALLED TO PROCEED TO SOME-TARGET
           STOP RUN.
       SOME-TARGET.
           DISPLAY "TARGET"
           GOBACK.
       NEVER-CALLED.
           DISPLAY "NEVER CALLED".
"""
        result = parse(source, recovery=FAIL_FAST, filename="alterdead.cbl")
        assert result.ast is not None

        dead_code_report = DeadCodeAnalyzer().analyze(result.ast)
        dead_names = {i.name for i in dead_code_report.dead_items}
        assert "NEVER-CALLED" in dead_names

        flow_report = ProgramFlowAnalyzer().analyze(result.ast)
        assert "NEVER-CALLED" in flow_report.unreachable_nodes


# ---------------------------------------------------------------------------
# _collect_entry_refs
# ---------------------------------------------------------------------------


class TestEntryReferences:
    """Regression tests for the audit finding: a paragraph containing an
    ENTRY statement is a legitimate alternate external entry point (callable
    via CALL 'entry-name') and must never be reported as dead code, even
    though nothing internally PERFORMs or GOes to it."""

    def test_entry_paragraph_not_reported_dead(self) -> None:
        prog = _make_program(
            paragraphs=[
                ("MAIN-PARA", [_continue()]),
                ("ALT-ENTRY-PARA", [_entry("'ALTENTRY'"), _continue()]),
            ]
        )
        report = DeadCodeAnalyzer().analyze(prog)
        dead = [i.name for i in report.dead_items]
        assert "ALT-ENTRY-PARA" not in dead

    def test_entry_paragraph_not_reported_dead_real_source(self) -> None:
        """End-to-end regression test using the finding's repro shape."""
        source = """\
       IDENTIFICATION DIVISION.
       PROGRAM-ID. ALTENTRYPROG.
       PROCEDURE DIVISION.
       MAIN-PARA.
           DISPLAY "IN MAIN".
           STOP RUN.
       ALT-ENTRY-PARA.
           ENTRY 'ALTENTRY'.
           DISPLAY "IN ALT ENTRY".
           GOBACK.
"""
        result = parse(source, recovery=FAIL_FAST, filename="altentry.cbl")
        assert result.errors == []

        report = DeadCodeAnalyzer().analyze(result.ast)
        dead = [i.name for i in report.dead_items]
        assert "ALT-ENTRY-PARA" not in dead

    def test_entry_paragraph_in_section_marks_section_referenced_too(self) -> None:
        """The paragraph's parent section must also not be reported dead
        (via ``_propagate_section_references``' upward propagation)."""
        prog = _make_program(
            paragraphs=[],
            sections=[
                (
                    "MAIN-SECTION",
                    [("MAIN-PARA", [_continue()])],
                ),
                (
                    "ALT-ENTRY-SECTION",
                    [("ALT-ENTRY-PARA", [_entry("'ALTENTRY'"), _continue()])],
                ),
            ],
        )
        report = DeadCodeAnalyzer().analyze(prog)
        dead = [i.name for i in report.dead_items]
        assert "ALT-ENTRY-PARA" not in dead
        assert "ALT-ENTRY-SECTION" not in dead

    def test_unrelated_paragraph_still_reported_dead(self) -> None:
        """An ENTRY elsewhere does not blanket-mark every paragraph
        referenced -- an actually-unreferenced paragraph is still dead.

        ALT-ENTRY-PARA ends with STOP RUN so it doesn't fall through into
        TRULY-DEAD.
        """
        prog = _make_program(
            paragraphs=[
                ("MAIN-PARA", [_continue()]),
                ("ALT-ENTRY-PARA", [_entry("'ALTENTRY'"), _stop_run()]),
                ("TRULY-DEAD", [_continue()]),
            ]
        )
        report = DeadCodeAnalyzer().analyze(prog)
        dead = [i.name for i in report.dead_items]
        assert "TRULY-DEAD" in dead
        assert "ALT-ENTRY-PARA" not in dead

    def test_whitespace_entry_name_does_not_mask_dead_paragraph(self) -> None:
        """An ENTRY statement with a whitespace-only literal name isn't a
        real alternate entry point (matches the same filter
        program_flow/scanner.py's collect_entry_points applies), so it must
        not mask an otherwise-dead paragraph.

        MAIN-PARA ends with STOP RUN so it doesn't fall through into
        BOGUS-ENTRY-PARA.
        """
        prog = _make_program(
            paragraphs=[
                ("MAIN-PARA", [_stop_run()]),
                ("BOGUS-ENTRY-PARA", [_entry("\n"), _continue()]),
            ]
        )
        report = DeadCodeAnalyzer().analyze(prog)
        dead = [i.name for i in report.dead_items]
        assert "BOGUS-ENTRY-PARA" in dead

    def test_empty_entry_name_does_not_mask_dead_paragraph(self) -> None:
        """Same as above for an ENTRY literal that is empty after quote
        stripping (``''``).

        MAIN-PARA ends with STOP RUN so it doesn't fall through into
        BOGUS-ENTRY-PARA.
        """
        prog = _make_program(
            paragraphs=[
                ("MAIN-PARA", [_stop_run()]),
                ("BOGUS-ENTRY-PARA", [_entry("''"), _continue()]),
            ]
        )
        report = DeadCodeAnalyzer().analyze(prog)
        dead = [i.name for i in report.dead_items]
        assert "BOGUS-ENTRY-PARA" in dead

    def test_none_entry_name_does_not_mask_dead_paragraph(self) -> None:
        """An EntryStatement whose entry_name was never set (None) doesn't
        mask an otherwise-dead paragraph.

        MAIN-PARA ends with STOP RUN so it doesn't fall through into
        BOGUS-ENTRY-PARA.
        """
        entry = EntryStatement(SourceLocation(1, 12))
        # set_entry_name is deliberately NOT called -> entry_name stays None
        prog = _make_program(
            paragraphs=[
                ("MAIN-PARA", [_stop_run()]),
                ("BOGUS-ENTRY-PARA", [entry, _continue()]),
            ]
        )
        report = DeadCodeAnalyzer().analyze(prog)
        dead = [i.name for i in report.dead_items]
        assert "BOGUS-ENTRY-PARA" in dead


# ---------------------------------------------------------------------------
# _collect_fallthrough_refs
# ---------------------------------------------------------------------------


class TestFallThroughReferences:
    """Regression tests for the audit finding: DeadCodeAnalyzer had no
    concept of fall-through at all, so any paragraph reached purely by
    falling off the end of the previous one -- the default shape of a
    straight-line COBOL program -- was reported dead."""

    def test_straight_line_program_has_no_dead_code(self) -> None:
        """The audit's exact repro: three paragraphs with no PERFORM/GO TO
        between them at all, the last ending in STOP RUN. All three run on
        every execution via fall-through alone."""
        source = """\
       IDENTIFICATION DIVISION.
       PROGRAM-ID. STRAIGHTLINE.
       PROCEDURE DIVISION.
       MAIN-PARA.
           DISPLAY 'IN MAIN'.
       PARA-TWO.
           DISPLAY 'IN TWO'.
       PARA-THREE.
           DISPLAY 'IN THREE'
           STOP RUN.
"""
        result = parse(source, recovery=FAIL_FAST, filename="straightline.cbl")
        assert result.ast is not None

        report = DeadCodeAnalyzer().analyze(result.ast)
        assert not report.has_dead_code

    def test_stop_run_cuts_off_fall_through(self) -> None:
        """A paragraph ending in STOP RUN does not fall through -- the next
        paragraph is dead unless something else references it."""
        prog = _make_program(
            [
                ("MAIN-PARA", [_stop_run()]),
                ("NEVER-REACHED", [_continue()]),
            ]
        )
        report = DeadCodeAnalyzer().analyze(prog)
        dead = [i.name for i in report.dead_items]
        assert "NEVER-REACHED" in dead

    def test_goback_cuts_off_fall_through(self) -> None:
        """A paragraph ending in GOBACK does not fall through."""
        prog = _make_program(
            [
                ("MAIN-PARA", [GobackStatement(SourceLocation(1, 12))]),
                ("NEVER-REACHED", [_continue()]),
            ]
        )
        report = DeadCodeAnalyzer().analyze(prog)
        dead = [i.name for i in report.dead_items]
        assert "NEVER-REACHED" in dead

    def test_exit_program_cuts_off_fall_through(self) -> None:
        """A paragraph ending in EXIT PROGRAM does not fall through."""
        exit_stmt = ExitStatement(SourceLocation(1, 12))
        exit_stmt.set_exit_type("PROGRAM")
        prog = _make_program(
            [
                ("MAIN-PARA", [exit_stmt]),
                ("NEVER-REACHED", [_continue()]),
            ]
        )
        report = DeadCodeAnalyzer().analyze(prog)
        dead = [i.name for i in report.dead_items]
        assert "NEVER-REACHED" in dead

    def test_unconditional_goto_cuts_off_fall_through(self) -> None:
        """A bare GO TO as a paragraph's own last statement does not fall
        through -- it always jumps away."""
        prog = _make_program(
            [
                ("MAIN-PARA", [_goto("PARA-C")]),
                ("NEVER-REACHED", [_continue()]),
                ("PARA-C", [_stop_run()]),
            ]
        )
        report = DeadCodeAnalyzer().analyze(prog)
        dead = [i.name for i in report.dead_items]
        assert "NEVER-REACHED" in dead

    def test_terminator_earlier_in_paragraph_still_cuts_off_fall_through(
        self,
    ) -> None:
        """A hard terminator that isn't the paragraph's LAST top-level
        statement still cuts off fall-through -- once reached it always
        fires, so anything physically written after it in the same
        paragraph is itself unreachable and doesn't change whether the
        paragraph as a whole falls through."""
        prog = _make_program(
            [
                ("MAIN-PARA", [_stop_run(), _continue()]),
                ("NEVER-REACHED", [_continue()]),
            ]
        )
        report = DeadCodeAnalyzer().analyze(prog)
        dead = [i.name for i in report.dead_items]
        assert "NEVER-REACHED" in dead

    def test_stop_literal_does_not_cut_off_fall_through(self) -> None:
        """STOP 'literal' (as opposed to STOP RUN) merely halts pending
        operator action -- execution continues at the next statement, so it
        must not be treated as a hard terminator."""
        stop_literal = StopStatement(SourceLocation(1, 12))
        stop_literal.stop_type = "literal"
        prog = _make_program(
            [
                ("MAIN-PARA", [stop_literal]),
                ("STILL-REACHED", [_stop_run()]),
            ]
        )
        report = DeadCodeAnalyzer().analyze(prog)
        dead = [i.name for i in report.dead_items]
        assert "STILL-REACHED" not in dead

    def test_computed_goto_does_not_cut_off_fall_through(self) -> None:
        """GO TO ... DEPENDING ON is conditional -- if the subscript matches
        none of the targets, execution falls through -- so it must not
        suppress fall-through crediting even as a paragraph's last
        statement."""
        prog = _make_program(
            [
                ("MAIN-PARA", [_goto_depending(["BRANCH-A", "BRANCH-B"], "WS-IDX")]),
                ("STILL-REACHED", [_stop_run()]),
                ("BRANCH-A", [_stop_run()]),
                ("BRANCH-B", [_stop_run()]),
            ]
        )
        report = DeadCodeAnalyzer().analyze(prog)
        dead = [i.name for i in report.dead_items]
        assert "STILL-REACHED" not in dead

    def test_conditional_goto_inside_if_does_not_cut_off_fall_through(self) -> None:
        """A GO TO nested inside an IF only fires when the condition is
        true -- the paragraph still falls through whenever it isn't, so it
        must not be treated the same as an unconditional last-statement
        GO TO."""
        source = """\
       IDENTIFICATION DIVISION.
       PROGRAM-ID. CONDGOTO.
       PROCEDURE DIVISION.
       PARA-A.
           IF WS-FLAG = 'Y'
               GO TO PARA-C
           END-IF.
       PARA-B.
           DISPLAY 'B'
           STOP RUN.
       PARA-C.
           DISPLAY 'C'
           STOP RUN.
"""
        result = parse(source, recovery=FAIL_FAST, filename="condgoto.cbl")
        assert result.ast is not None

        report = DeadCodeAnalyzer().analyze(result.ast)
        dead = [i.name for i in report.dead_items]
        assert "PARA-B" not in dead

    def test_fall_through_does_not_cascade_from_an_unreached_paragraph(self) -> None:
        """A chain of non-terminating paragraphs that are themselves never
        reached must not credit each other purely for standing next to one
        another -- fall-through only propagates from a paragraph that is
        itself already known to be reachable."""
        prog = _make_program(
            [
                ("MAIN-PARA", [_stop_run()]),
                ("DEAD-1", [_continue()]),
                ("DEAD-2", [_continue()]),
                ("DEAD-3", [_stop_run()]),
            ]
        )
        report = DeadCodeAnalyzer().analyze(prog)
        dead = [i.name for i in report.dead_items]
        assert "DEAD-1" in dead
        assert "DEAD-2" in dead
        assert "DEAD-3" in dead

    def test_fall_through_into_section_header_reaches_its_first_paragraph(
        self,
    ) -> None:
        """A SECTION header has no statements of its own -- falling into one
        from a non-terminating predecessor must reach its first paragraph
        too."""
        prog = _make_program(
            paragraphs=[],
            sections=[
                ("FIRST-SECTION", [("FIRST-PARA", [_continue()])]),
                ("SECOND-SECTION", [("SECOND-PARA", [_stop_run()])]),
            ],
        )
        report = DeadCodeAnalyzer().analyze(prog)
        dead = [i.name for i in report.dead_items]
        assert not dead

    def test_fall_through_agrees_with_program_flow_analyzer(self) -> None:
        """DeadCodeAnalyzer and ProgramFlowAnalyzer must agree on the
        straight-line case -- prior to this fix they disagreed (dead_code.py
        had no fall-through concept at all)."""
        source = """\
       IDENTIFICATION DIVISION.
       PROGRAM-ID. AGREETEST.
       PROCEDURE DIVISION.
       MAIN-PARA.
           DISPLAY 'IN MAIN'.
       PARA-TWO.
           DISPLAY 'IN TWO'.
       PARA-THREE.
           DISPLAY 'IN THREE'
           STOP RUN.
"""
        result = parse(source, recovery=FAIL_FAST, filename="agreetest.cbl")
        assert result.ast is not None

        dead_report = DeadCodeAnalyzer().analyze(result.ast)
        flow_report = ProgramFlowAnalyzer().analyze(result.ast)

        assert not dead_report.has_dead_code
        assert flow_report.unreachable_nodes == []


# ---------------------------------------------------------------------------
# _propagate_section_references: downward broadcast must not resurrect
# siblings referenced only indirectly via another paragraph's own direct
# reference (2026-08-13 audit finding).
# ---------------------------------------------------------------------------


class TestSectionPropagationDoesNotResurrectSiblings:
    """Regression tests for the bug fixed by reordering
    `_propagate_section_references` to run its downward pass (section ->
    all paragraphs) before its upward pass (paragraph -> parent section),
    using only references that already existed beforehand.

    Before the fix, the upward pass ran first: any paragraph directly
    PERFORMed/GONE TO bootstrapped its *entire* parent section into
    "referenced," and the subsequent downward pass then broadcast that to
    every sibling paragraph -- including ones nothing actually calls and
    that fall-through never reaches. A plain `PERFORM child-paragraph`
    does not execute the rest of its section, unlike `PERFORM
    section-name`, which does.
    """

    def test_perform_of_one_paragraph_does_not_revive_dead_sibling(self) -> None:
        """PERFORM PARA-B (not PERFORM SEC-A) reaches only PARA-B -- it must
        not resurrect PARA-A, an unrelated sibling in the same section that
        nothing PERFORMs/GOes TO and that fall-through never reaches.

        MAIN-PARA ends with STOP RUN so it doesn't fall through into SEC-A.
        `_make_program` builds either sections or top-level paragraphs, not
        both, so MAIN-PARA lives in its own leading section here (same
        pattern as `test_sections_and_nested_paragraphs`).
        """
        prog = _make_program(
            paragraphs=[],
            sections=[
                ("MAIN-SECTION", [("MAIN-PARA", [_perform("PARA-B"), _stop_run()])]),
                (
                    "SEC-A",
                    [
                        ("PARA-A", [_continue()]),
                        ("PARA-B", [_continue()]),
                    ],
                ),
            ],
        )
        report = DeadCodeAnalyzer().analyze(prog)
        dead = [i.name for i in report.dead_items]
        assert "PARA-A" in dead
        assert "PARA-B" not in dead
        # SEC-A itself is still not dead -- one of its paragraphs is used.
        assert "SEC-A" not in dead

    def test_perform_section_name_still_marks_all_its_paragraphs(self) -> None:
        """A genuine PERFORM of the section name itself is unaffected by the
        fix -- real COBOL semantics say PERFORMing a section runs every
        paragraph in it from first to last, so all of them must stay
        referenced."""
        prog = _make_program(
            paragraphs=[],
            sections=[
                ("MAIN-SECTION", [("MAIN-PARA", [_perform("SEC-A"), _stop_run()])]),
                (
                    "SEC-A",
                    [
                        ("PARA-A", [_continue()]),
                        ("PARA-B", [_continue()]),
                    ],
                ),
            ],
        )
        report = DeadCodeAnalyzer().analyze(prog)
        assert not report.dead_items

    def test_goto_section_name_still_marks_all_its_paragraphs(self) -> None:
        """GO TO the section name itself is a direct reference too -- it
        must still cascade to every paragraph in the section via
        fall-through."""
        prog = _make_program(
            paragraphs=[],
            sections=[
                ("MAIN-SECTION", [("MAIN-PARA", [_goto("SEC-A")])]),
                (
                    "SEC-A",
                    [
                        ("PARA-A", [_continue()]),
                        ("PARA-B", [_stop_run()]),
                    ],
                ),
            ],
        )
        report = DeadCodeAnalyzer().analyze(prog)
        assert not report.dead_items


# ---------------------------------------------------------------------------
# Defensive/edge-case branches: malformed AST shapes and inline statements
# with no procedure-name operand, exercised directly to reach 100% branch
# coverage on this module.
# ---------------------------------------------------------------------------


class TestDefensiveEdgeCases:
    def test_section_with_blank_name_still_collects_its_paragraphs(self) -> None:
        """A CobolSection with no name (a malformed/synthetic node) still has
        its paragraphs collected as procedures -- they just aren't tied to
        any section for propagation purposes, since there is no section name
        to key `_section_paragraphs`/`_paragraph_section` on."""
        prog = _make_program(
            paragraphs=[],
            sections=[("", [("ORPHAN-PARA", [_continue()])])],
        )
        report = DeadCodeAnalyzer().analyze(prog)
        assert report.total_procedures == 1
        dead = [i.name for i in report.dead_items]
        # The first (and only) procedure is the entry point.
        assert "ORPHAN-PARA" not in dead

    def test_invalid_paragraph_name_inside_a_named_section_is_skipped(self) -> None:
        """A synthetic paragraph named '.' inside a real section is excluded
        from the analysis, same as at the top level."""
        prog = _make_program(
            paragraphs=[],
            sections=[
                (
                    "REAL-SECTION",
                    [(".", [_continue()]), ("REAL-PARA", [_continue()])],
                )
            ],
        )
        report = DeadCodeAnalyzer().analyze(prog)
        assert report.total_procedures == 2  # REAL-SECTION + REAL-PARA only

    def test_invalid_top_level_paragraph_name_is_skipped(self) -> None:
        """A synthetic top-level paragraph named '.' is excluded from the
        analysis entirely -- it's neither counted nor reported dead."""
        prog = _make_program(
            paragraphs=[("MAIN-PARA", [_stop_run()]), (".", [_continue()])],
        )
        report = DeadCodeAnalyzer().analyze(prog)
        assert report.total_procedures == 1

    def test_duplicate_top_level_paragraph_name_counted_once(self) -> None:
        """Two top-level paragraphs sharing a name (malformed source) are
        only registered once -- the second occurrence hits the dedup guard
        rather than becoming a duplicate report entry."""
        prog = _make_program(
            paragraphs=[
                ("MAIN-PARA", [_perform("DUP-PARA"), _stop_run()]),
                ("DUP-PARA", [_continue()]),
                ("DUP-PARA", [_continue()]),
            ],
        )
        report = DeadCodeAnalyzer().analyze(prog)
        assert report.total_procedures == 2
        dead = [i.name for i in report.dead_items]
        assert "DUP-PARA" not in dead

    def test_inline_perform_with_no_target_paragraph_adds_no_reference(self) -> None:
        """An inline PERFORM (e.g. PERFORM UNTIL ... END-PERFORM) has no
        `target_paragraph` -- it must not be treated as a reference to
        anything."""
        prog = _make_program(
            paragraphs=[
                ("MAIN-PARA", [PerformStatement(SourceLocation(1, 12)), _stop_run()]),
                ("UNREACHED", [_continue()]),
            ],
        )
        report = DeadCodeAnalyzer().analyze(prog)
        dead = [i.name for i in report.dead_items]
        assert "UNREACHED" in dead

    def test_merge_without_output_procedure_thru_adds_no_range(self) -> None:
        """MERGE with an output procedure but no THRU clause must not touch
        `_mark_thru_ranges` at all.

        MRG-PROC ends with STOP RUN so it doesn't fall through into
        UNREACHED -- the only thing under test is that the missing THRU
        clause doesn't trigger range-marking.
        """
        prog = _make_program(
            paragraphs=[
                ("MAIN-PARA", [_merge_stmt(output_proc="MRG-PROC"), _stop_run()]),
                ("MRG-PROC", [_stop_run()]),
                ("UNREACHED", [_continue()]),
            ],
        )
        report = DeadCodeAnalyzer().analyze(prog)
        dead = [i.name for i in report.dead_items]
        assert "MRG-PROC" not in dead
        assert "UNREACHED" in dead

    def test_merge_thru_with_no_output_procedure_is_a_noop_range(self) -> None:
        """A MERGE statement whose `output_procedure_thru` is set without a
        corresponding `output_procedure` (malformed/partial construction)
        must not crash `_mark_thru_ranges` -- an empty `start` resolves to no key, so
        no range is recorded and `_ordered_procedures` is never indexed."""
        stmt = MergeStatement(SourceLocation(1, 12))
        stmt.set_file_name("FILE-MERGE")
        stmt.set_output_procedure("", "MRG-END")
        prog = _make_program(
            paragraphs=[
                ("MAIN-PARA", [stmt, _stop_run()]),
                ("MRG-END", [_continue()]),
            ],
        )
        report = DeadCodeAnalyzer().analyze(prog)
        dead = [i.name for i in report.dead_items]
        # MRG-END is still referenced directly (output_procedure_thru is
        # always added as its own reference), just not via range-marking.
        assert "MRG-END" not in dead

    def test_alter_with_blank_target_adds_no_reference(self) -> None:
        """A malformed ALTER alteration with a blank `to_paragraph` (parser
        error-recovery shape) must not add a bogus empty-string reference."""
        prog = _make_program(
            paragraphs=[
                ("MAIN-PARA", [_alter("SWITCH-PARA", ""), _stop_run()]),
                ("SWITCH-PARA", [_continue()]),
            ],
        )
        report = DeadCodeAnalyzer().analyze(prog)
        dead = [i.name for i in report.dead_items]
        assert "SWITCH-PARA" in dead

    def test_entry_statement_with_no_parent_paragraph_adds_no_reference(self) -> None:
        """An ENTRY statement not attached to any paragraph resolves
        `section_name` to None (nothing to walk up the parent chain to) --
        it must not raise or add a bogus reference."""
        stmt = EntryStatement(SourceLocation(1, 12))
        stmt.set_entry_name("'ORPHAN-ENTRY'")
        prog = _make_program(
            paragraphs=[("MAIN-PARA", [_stop_run()])],
        )
        # Append directly to the paragraph's statement list without going
        # through add_statement()/add_child(), so the statement has no
        # parent and `section_name` falls through to None -- mirrors the
        # defensive path in `_collect_entry_refs`. get_all_statements()
        # still finds it via its dedicated "Paragraph.statements" traversal.
        prog.procedure_division.paragraphs[0].statements.append(stmt)
        report = DeadCodeAnalyzer().analyze(prog)
        assert not report.has_dead_code
