"""Dead code analysis: section exits, terminators, contained programs and THRU ranges."""

from lucille.cobol.analysis.dead_code import DeadCodeAnalyzer
from lucille.cobol.analysis.program_flow import ProgramFlowAnalyzer
from tests.cobol._builders import FAIL_FAST, parse
from tests.cobol.unit.analysis.dead_code._helpers import (
    _continue,
    _dead_names,
    _goto,
    _make_program,
    _perform,
    _sort_with_procedures,
    _stop_run,
    _thru_program,
)


def _section_exit_program(main_body: str, init_start: str, extra: str = "") -> str:
    return f"""\
       IDENTIFICATION DIVISION.
       PROGRAM-ID. DC4.
       DATA DIVISION.
       WORKING-STORAGE SECTION.
       01 WS-A PIC 9.
       PROCEDURE DIVISION.
       0000-MAIN SECTION.
       0000-START.
{main_body}
       1000-INIT SECTION.
       1000-START.
{init_start}
       1000-EXIT.
           EXIT.
{extra}\
       9000-OBSOLETE SECTION.
       9000-START.
           DISPLAY 'OLD'.
       9000-EXIT.
           EXIT.
"""


class TestSectionExitGoTo:
    """Issue #312: ``GO TO nnnn-EXIT`` inside a PERFORMed SECTION returns to
    the performer, like the THRU idiom; it must not make the exit paragraph
    a fall-through source that keeps every later section alive."""

    _CONDITIONAL_GOTO = """\
           MOVE 1 TO WS-A
           IF WS-A = 1
              GO TO 1000-EXIT
           END-IF
           DISPLAY 'MORE'."""

    def test_issue_repro_reports_later_section_dead(self) -> None:
        source = _section_exit_program(
            "           PERFORM 1000-INIT\n           STOP RUN.",
            self._CONDITIONAL_GOTO,
        )
        assert _dead_names(source) == ["9000-EXIT", "9000-OBSOLETE", "9000-START"]

    def test_unconditional_goto_exit_in_performed_section(self) -> None:
        source = _section_exit_program(
            "           PERFORM 1000-INIT\n           STOP RUN.",
            "           GO TO 1000-EXIT.",
        )
        assert _dead_names(source) == ["9000-EXIT", "9000-OBSOLETE", "9000-START"]

    def test_sort_input_procedure_section_exit(self) -> None:
        """SORT INPUT PROCEDURE IS a section: same return-at-section-end."""
        prog = _make_program(
            [],
            sections=[
                (
                    "MAIN-S",
                    [
                        (
                            "MAIN-P",
                            [_sort_with_procedures(input_proc="IN-S"), _stop_run()],
                        )
                    ],
                ),
                (
                    "IN-S",
                    [
                        ("IN-START", [_goto("IN-EXIT")]),
                        ("IN-EXIT", [_continue()]),
                    ],
                ),
                ("DEAD-S", [("DEAD-P", [_continue()])]),
            ],
        )
        report = DeadCodeAnalyzer().analyze(prog)
        assert sorted(i.name for i in report.dead_items) == ["DEAD-P", "DEAD-S"]

    def test_section_also_fallen_into_keeps_running_past_exit(self) -> None:
        """No STOP RUN: 1000-INIT is also entered by fall-through, and on that
        path the jump onto 1000-EXIT runs on into 9000-OBSOLETE."""
        source = _section_exit_program(
            "           PERFORM 1000-INIT.",
            "           GO TO 1000-EXIT.",
        )
        assert _dead_names(source) == []

    def test_section_also_gone_to_keeps_running_past_exit(self) -> None:
        source = _section_exit_program(
            "           PERFORM 1000-INIT\n           GO TO 1000-INIT.",
            "           GO TO 1000-EXIT.",
        )
        assert _dead_names(source) == []

    def test_performed_section_also_jumped_into_from_outside(self) -> None:
        """A GO TO from another section into a performed section's paragraph
        enters it without a PERFORM: its exit runs on into 9000-OBSOLETE."""
        source = _section_exit_program(
            "           PERFORM 1000-INIT\n           GO TO 1000-START.",
            "           GO TO 1000-EXIT.",
        )
        assert _dead_names(source) == []

    def test_performed_section_middle_paragraph_jumped_into(self) -> None:
        source = _section_exit_program(
            "           PERFORM 1000-INIT\n           GO TO 1000-MID.",
            "           GO TO 1000-EXIT.\n       1000-MID.\n"
            "           GO TO 1000-EXIT.",
        )
        assert _dead_names(source) == []

    def test_performed_section_exit_gone_to_from_outside(self) -> None:
        source = _section_exit_program(
            "           PERFORM 1000-INIT\n           GO TO 1000-EXIT.",
            "           GO TO 1000-EXIT.",
        )
        assert _dead_names(source) == []

    def test_performed_section_holding_an_entry_runs_past_exit(self) -> None:
        source = _section_exit_program(
            "           PERFORM 1000-INIT\n           STOP RUN.",
            "           ENTRY 'ALTENT'\n           GO TO 1000-EXIT.",
        )
        assert _dead_names(source) == []

    def test_goto_exit_of_unperformed_section_still_falls_through(self) -> None:
        """Only a performed section's exit returns; a section entered by GO
        TO alone runs on past its exit as before."""
        source = _section_exit_program(
            "           GO TO 1000-INIT.",
            "           GO TO 1000-EXIT.",
        )
        assert _dead_names(source) == []


class TestFallThroughOnlyEscapesReachableRuns:
    """Regression tests for the audit finding that fall-through was credited
    out of *any* referenced procedure, PERFORM targets included.

    A PERFORM returns to its caller at the end of its range -- it does not
    run on into the next paragraph. Treating it as if it did gave every
    paragraph after a performed one a fall-through edge that cannot happen
    at runtime, and since the canonical COBOL program is a MAIN paragraph
    of PERFORMs followed by the paragraphs it performs, the analyzer
    reported *no dead code at all* for the shape it is most often pointed
    at.
    """

    def test_canonical_perform_structured_program_reports_its_dead_paragraphs(
        self,
    ) -> None:
        """The audit's repro: MAIN performs three paragraphs, two others are
        never referenced by anything."""
        source = """\
       IDENTIFICATION DIVISION.
       PROGRAM-ID. TYPICAL.
       DATA DIVISION.
       WORKING-STORAGE SECTION.
       01 A PIC 9.
       PROCEDURE DIVISION.
       0000-MAIN.
           PERFORM 1000-INIT.
           PERFORM 2000-PROCESS.
           PERFORM 3000-TERM.
           STOP RUN.
       1000-INIT.
           MOVE 1 TO A.
       2000-PROCESS.
           MOVE 2 TO A.
       3000-TERM.
           MOVE 3 TO A.
       9998-ALSO-DEAD.
           MOVE 8 TO A.
       9999-NEVER-CALLED.
           MOVE 9 TO A.
"""
        result = parse(source, recovery=FAIL_FAST, filename="typical.cbl")
        assert result.ast is not None

        report = DeadCodeAnalyzer().analyze(result.ast)
        assert sorted(item.name for item in report.dead_items) == [
            "9998-ALSO-DEAD",
            "9999-NEVER-CALLED",
        ]

    def test_perform_target_does_not_revive_the_paragraph_after_it(self) -> None:
        """The minimal case: PERFORM P-USED returns at P-USED's end, so
        P-ORPHAN is not reached by falling out of it."""
        prog = _make_program(
            [
                ("MAIN-P", [_perform("P-USED"), _stop_run()]),
                ("P-USED", [_continue()]),
                ("P-ORPHAN", [_continue()]),
            ]
        )
        report = DeadCodeAnalyzer().analyze(prog)
        assert [item.name for item in report.dead_items] == ["P-ORPHAN"]

    def test_goto_target_does_still_fall_through(self) -> None:
        """A GO TO lands in its target and carries on from there, so the
        paragraph after the target IS reachable -- unlike a PERFORM."""
        prog = _make_program(
            [
                ("MAIN-P", [_goto("P-B")]),
                ("P-A", [_continue()]),
                ("P-B", [_continue()]),
                ("P-C", [_stop_run()]),
            ]
        )
        report = DeadCodeAnalyzer().analyze(prog)
        assert [item.name for item in report.dead_items] == ["P-A"]

    def test_entry_paragraph_falls_through(self) -> None:
        """An ENTRY paragraph is an external entry point: a CALL starts
        execution there and runs on into what follows."""
        source = """\
       IDENTIFICATION DIVISION.
       PROGRAM-ID. WITHENTRY.
       DATA DIVISION.
       WORKING-STORAGE SECTION.
       01 A PIC 9.
       PROCEDURE DIVISION.
       MAIN-P.
           STOP RUN.
       ALT-ENTRY.
           ENTRY 'ALTENT'.
           MOVE 1 TO A.
       AFTER-ENTRY.
           MOVE 2 TO A.
           GOBACK.
"""
        result = parse(source, recovery=FAIL_FAST, filename="withentry.cbl")
        assert result.ast is not None

        report = DeadCodeAnalyzer().analyze(result.ast)
        assert [item.name for item in report.dead_items] == []

    def test_straight_line_fall_through_still_works(self) -> None:
        """The behaviour fall-through was added for is unchanged: with no
        PERFORM or GO TO anywhere, every paragraph runs."""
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
        assert not DeadCodeAnalyzer().analyze(result.ast).has_dead_code

    def test_perform_thru_range_is_still_fully_referenced(self) -> None:
        """PERFORM A THRU C marks the whole range, but must not escape past
        C: ORPHAN sits after the range and nothing reaches it."""
        prog = _make_program(
            [
                ("MAIN-P", [_perform("STEP-A", thru="STEP-C"), _stop_run()]),
                ("STEP-A", [_continue()]),
                ("STEP-B", [_continue()]),
                ("STEP-C", [_continue()]),
                ("ORPHAN", [_continue()]),
            ]
        )
        report = DeadCodeAnalyzer().analyze(prog)
        assert [item.name for item in report.dead_items] == ["ORPHAN"]


class TestSectionParagraphsAfterTerminator:
    """A referenced section does not make every paragraph in it live: one
    after a paragraph that ends the run (STOP RUN, GOBACK, an unconditional
    GO TO) is never reached by running the section."""

    def test_paragraph_after_stop_run_in_fallen_into_section_is_dead(self) -> None:
        source = """\
       IDENTIFICATION DIVISION.
       PROGRAM-ID. FALLSEC.
       PROCEDURE DIVISION.
       MAIN SECTION.
       M1.
           DISPLAY 'M'.
       S2 SECTION.
       P1.
           DISPLAY 'X'
           STOP RUN.
       P2.
           DISPLAY 'Y'.
"""
        result = parse(source, recovery=FAIL_FAST, filename="fallsec.cbl")
        assert result.ast is not None
        report = DeadCodeAnalyzer().analyze(result.ast)
        assert [item.name for item in report.dead_items] == ["P2"]

    def test_paragraph_jumped_over_in_performed_section_is_dead(self) -> None:
        source = """\
       IDENTIFICATION DIVISION.
       PROGRAM-ID. JUMPSEC.
       PROCEDURE DIVISION.
       MAIN SECTION.
       M1.
           PERFORM S2
           STOP RUN.
       S2 SECTION.
       P1.
           GO TO P3.
       P2.
           DISPLAY 'Y'.
       P3.
           EXIT.
"""
        result = parse(source, recovery=FAIL_FAST, filename="jumpsec.cbl")
        assert result.ast is not None
        report = DeadCodeAnalyzer().analyze(result.ast)
        assert [item.name for item in report.dead_items] == ["P2"]

    def test_performed_section_without_terminator_is_all_live(self) -> None:
        source = """\
       IDENTIFICATION DIVISION.
       PROGRAM-ID. LIVESEC.
       PROCEDURE DIVISION.
       MAIN SECTION.
       M1.
           PERFORM S2
           STOP RUN.
       S2 SECTION.
       P1.
           DISPLAY 'X'.
       P2.
           DISPLAY 'Y'.
"""
        result = parse(source, recovery=FAIL_FAST, filename="livesec.cbl")
        assert result.ast is not None
        assert not DeadCodeAnalyzer().analyze(result.ast).has_dead_code


class TestContainedProgramScope:
    """Procedure names are local to a program unit: a nested program's
    PERFORM / ENTRY names its own paragraph, never its container's."""

    SOURCE = """\
       IDENTIFICATION DIVISION.
       PROGRAM-ID. OUTER.
       PROCEDURE DIVISION.
       MAIN-PARA.
           DISPLAY 'X'
           STOP RUN.
       HELPER.
           DISPLAY 'DEAD IN OUTER'.
       IDENTIFICATION DIVISION.
       PROGRAM-ID. INNER.
       PROCEDURE DIVISION.
       IN-MAIN.
           PERFORM HELPER
           GOBACK.
       HELPER.
           DISPLAY 'LIVE IN INNER'.
       END PROGRAM INNER.
       END PROGRAM OUTER.
"""

    def test_inner_perform_does_not_revive_outer_paragraph(self) -> None:
        result = parse(self.SOURCE, recovery=FAIL_FAST, filename="nested.cbl")
        assert result.ast is not None
        report = DeadCodeAnalyzer().analyze(result.ast)
        assert [item.name for item in report.dead_items] == ["HELPER"]

    def test_inner_program_itself_still_sees_its_own_perform(self) -> None:
        result = parse(self.SOURCE, recovery=FAIL_FAST, filename="nested.cbl")
        assert result.ast is not None
        inner = next(
            unit for unit in result.ast.program_units() if unit.program_name == "INNER"
        )
        assert not DeadCodeAnalyzer().analyze(inner).has_dead_code

    def test_inner_entry_is_not_an_outer_entry_point(self) -> None:
        source = """\
       IDENTIFICATION DIVISION.
       PROGRAM-ID. OUTER.
       PROCEDURE DIVISION.
       MAIN-PARA.
           STOP RUN.
       ALT-PARA.
           DISPLAY 'DEAD IN OUTER'.
       IDENTIFICATION DIVISION.
       PROGRAM-ID. INNER.
       PROCEDURE DIVISION.
       ALT-PARA.
           ENTRY 'ALTIN'
           GOBACK.
       END PROGRAM INNER.
       END PROGRAM OUTER.
"""
        result = parse(source, recovery=FAIL_FAST, filename="nested_entry.cbl")
        assert result.ast is not None
        dead = [i.name for i in DeadCodeAnalyzer().analyze(result.ast).dead_items]
        assert dead == ["ALT-PARA"]
        flow = ProgramFlowAnalyzer().analyze(result.ast)
        assert "ALT-PARA" not in flow.entry_points
        assert "ALT-PARA" in flow.unreachable_nodes


class TestThruRangeSkippedMembers:
    """Issue #381: a ``PERFORM A THRU C`` range runs its members in source
    order, so a member every path jumps over is dead -- the range does not
    make it live just by containing it."""

    def test_issue_repro_stub_skipped_by_goto_exit_is_dead(self) -> None:
        source = _thru_program("""\
       0000-MAIN.
           PERFORM 1000-PROC THRU 1000-EXIT
           STOP RUN.
       1000-PROC.
           IF WS-X = 1 GO TO 1000-EXIT END-IF
           DISPLAY 'WORK'
           GO TO 1000-EXIT.
       1000-OLD-CODE.
           DISPLAY 'NEVER RUNS'.
       1000-EXIT.
           EXIT.
""")
        assert _dead_names(source) == ["1000-OLD-CODE"]

    def test_members_skipped_across_sections_are_dead(self) -> None:
        source = _thru_program("""\
       0000-MAIN SECTION.
       0000-START.
           PERFORM 2000-A THRU 2000-C
           STOP RUN.
       2000-A SECTION.
       2000-A1.
           GO TO 2000-B2.
       2000-A2.
           DISPLAY 'SKIPPED'.
       2000-B SECTION.
       2000-B1.
           DISPLAY 'SKIPPED'.
       2000-B2.
           DISPLAY 'RUNS'.
       2000-C SECTION.
       2000-C1.
           EXIT.
""")
        assert _dead_names(source) == ["2000-A2", "2000-B1"]

    def test_range_without_terminator_is_all_live(self) -> None:
        source = _thru_program("""\
       0000-MAIN.
           PERFORM 1000-PROC THRU 1000-EXIT
           STOP RUN.
       1000-PROC.
           IF WS-X = 1 GO TO 1000-EXIT END-IF
           DISPLAY 'WORK'.
       1000-MORE.
           DISPLAY 'MORE'.
       1000-EXIT.
           EXIT.
""")
        assert _dead_names(source) == []

    def test_member_reached_by_goto_resumes_the_walk(self) -> None:
        """A GO TO into the middle of the range lands there and runs on, so
        everything after the landing point is live; only the skipped stub
        between is dead."""
        source = _thru_program("""\
       0000-MAIN.
           PERFORM 1000-PROC THRU 1000-EXIT
           STOP RUN.
       1000-PROC.
           GO TO 1000-RESUME.
       1000-STUB.
           DISPLAY 'NEVER'.
       1000-RESUME.
           DISPLAY 'RESUMED'.
       1000-TAIL.
           DISPLAY 'TAIL'.
       1000-EXIT.
           EXIT.
""")
        assert _dead_names(source) == ["1000-STUB"]

    def test_skipped_member_performed_elsewhere_stays_live(self) -> None:
        source = _thru_program("""\
       0000-MAIN.
           PERFORM 1000-PROC THRU 1000-EXIT
           PERFORM 1000-OLD-CODE
           STOP RUN.
       1000-PROC.
           GO TO 1000-EXIT.
       1000-OLD-CODE.
           DISPLAY 'PERFORMED DIRECTLY'.
       1000-EXIT.
           EXIT.
""")
        assert _dead_names(source) == []

    def test_sort_input_procedure_thru_range_is_walked(self) -> None:
        prog = _make_program(
            paragraphs=[
                (
                    "MAIN",
                    [
                        _sort_with_procedures(
                            input_proc="IN-START", input_thru="IN-END"
                        ),
                        _stop_run(),
                    ],
                ),
                ("IN-START", [_goto("IN-END")]),
                ("IN-STUB", [_continue()]),
                ("IN-END", [_continue()]),
            ]
        )
        dead = [i.name for i in DeadCodeAnalyzer().analyze(prog).dead_items]
        assert dead == ["IN-STUB"]
