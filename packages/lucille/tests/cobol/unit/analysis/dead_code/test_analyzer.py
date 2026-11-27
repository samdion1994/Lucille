"""Dead code (unreferenced procedure) analysis: analyzer, report and parsed programs."""

from lucille.cobol.analysis.dead_code import (
    DeadCodeAnalyzer,
    DeadCodeItem,
    DeadCodeReport,
)
from lucille.cobol.models.ast_base import SourceLocation
from lucille.cobol.models.program import CobolDivision, CobolProgram
from tests.cobol._builders import FAIL_FAST, parse
from tests.cobol.unit.analysis.dead_code._helpers import (
    _alter,
    _continue,
    _goto,
    _goto_depending,
    _make_program,
    _perform,
    _sort_with_procedures,
    _stop_run,
)

# ---------------------------------------------------------------------------
# Tests: DeadCodeAnalyzer
# ---------------------------------------------------------------------------


class TestDeadCodeAnalyzer:
    """Tests for the DeadCodeAnalyzer class."""

    def test_no_dead_code_all_referenced(self) -> None:
        """All paragraphs are referenced -> no dead code."""
        prog = _make_program(
            [
                ("MAIN-LOGIC", [_perform("PROCESS-DATA"), _perform("CLEANUP")]),
                ("PROCESS-DATA", [_continue()]),
                ("CLEANUP", [_continue()]),
            ]
        )
        analyzer = DeadCodeAnalyzer()
        report = analyzer.analyze(prog)

        assert not report.has_dead_code
        assert report.dead_count == 0
        assert report.total_procedures == 3
        assert report.referenced_procedures == 3

    def test_detect_unreferenced_paragraph(self) -> None:
        """A paragraph never referenced should be detected as dead.

        PROCESS-DATA ends with STOP RUN so it doesn't fall through into
        UNUSED-PARA -- the only thing under test is direct PERFORM
        reference tracking, not fall-through.
        """
        prog = _make_program(
            [
                ("MAIN-LOGIC", [_perform("PROCESS-DATA")]),
                ("PROCESS-DATA", [_stop_run()]),
                ("UNUSED-PARA", [_continue()]),
            ]
        )
        analyzer = DeadCodeAnalyzer()
        report = analyzer.analyze(prog)

        assert report.has_dead_code
        assert report.dead_count == 1
        assert report.dead_items[0].name == "UNUSED-PARA"
        assert report.dead_items[0].procedure_type == "PARAGRAPH"

    def test_entry_point_always_referenced(self) -> None:
        """The first paragraph is always referenced (entry point).

        ENTRY-POINT ends with STOP RUN so it doesn't fall through into
        UNREFERENCED -- the only thing under test is entry-point marking.
        """
        prog = _make_program(
            [
                ("ENTRY-POINT", [_stop_run()]),
                ("UNREFERENCED", [_continue()]),
            ]
        )
        analyzer = DeadCodeAnalyzer()
        report = analyzer.analyze(prog)

        assert report.dead_count == 1
        assert report.dead_items[0].name == "UNREFERENCED"
        # Entry point is NOT in dead items
        dead_names = [item.name for item in report.dead_items]
        assert "ENTRY-POINT" not in dead_names

    def test_perform_thru_marks_range(self) -> None:
        """PERFORM A THRU C should mark A, B, and C as referenced.

        STEP-C ends with STOP RUN so it doesn't fall through into ORPHAN --
        the only thing under test is THRU-range reference tracking.
        """
        prog = _make_program(
            [
                ("MAIN-LOGIC", [_perform("STEP-A", thru="STEP-C")]),
                ("STEP-A", [_continue()]),
                ("STEP-B", [_continue()]),
                ("STEP-C", [_stop_run()]),
                ("ORPHAN", [_continue()]),
            ]
        )
        analyzer = DeadCodeAnalyzer()
        report = analyzer.analyze(prog)

        dead_names = [item.name for item in report.dead_items]
        assert "STEP-A" not in dead_names
        assert "STEP-B" not in dead_names
        assert "STEP-C" not in dead_names
        assert "ORPHAN" in dead_names

    def test_goto_marks_target(self) -> None:
        """GO TO should mark its target as referenced."""
        prog = _make_program(
            [
                ("MAIN-LOGIC", [_goto("ERROR-HANDLER")]),
                ("ERROR-HANDLER", [_continue()]),
            ]
        )
        analyzer = DeadCodeAnalyzer()
        report = analyzer.analyze(prog)

        assert not report.has_dead_code

    def test_goto_depending_marks_all_targets(self) -> None:
        """GO TO ... DEPENDING ON should mark all target paragraphs.

        STEP-3 ends with STOP RUN so it doesn't fall through into ORPHAN --
        the only thing under test is computed GO TO reference tracking.
        """
        prog = _make_program(
            [
                (
                    "MAIN-LOGIC",
                    [_goto_depending(["STEP-1", "STEP-2", "STEP-3"], "WS-IDX")],
                ),
                ("STEP-1", [_continue()]),
                ("STEP-2", [_continue()]),
                ("STEP-3", [_stop_run()]),
                ("ORPHAN", [_continue()]),
            ]
        )
        analyzer = DeadCodeAnalyzer()
        report = analyzer.analyze(prog)

        dead_names = [item.name for item in report.dead_items]
        assert "STEP-1" not in dead_names
        assert "STEP-2" not in dead_names
        assert "STEP-3" not in dead_names
        assert "ORPHAN" in dead_names

    def test_sort_procedures_referenced(self) -> None:
        """SORT INPUT/OUTPUT PROCEDURE should mark targets as referenced.

        OUTPUT-PROC ends with STOP RUN so it doesn't fall through into
        ORPHAN -- the only thing under test is SORT reference tracking.
        """
        prog = _make_program(
            [
                (
                    "MAIN-LOGIC",
                    [
                        _sort_with_procedures(
                            input_proc="INPUT-PROC", output_proc="OUTPUT-PROC"
                        )
                    ],
                ),
                ("INPUT-PROC", [_continue()]),
                ("OUTPUT-PROC", [_stop_run()]),
                ("ORPHAN", [_continue()]),
            ]
        )
        analyzer = DeadCodeAnalyzer()
        report = analyzer.analyze(prog)

        dead_names = [item.name for item in report.dead_items]
        assert "INPUT-PROC" not in dead_names
        assert "OUTPUT-PROC" not in dead_names
        assert "ORPHAN" in dead_names

    def test_alter_references(self) -> None:
        """ALTER should mark only the new jump target (to_paragraph) as
        referenced, not the paragraph whose GO TO is being modified
        (from_paragraph).

        MAIN-LOGIC and NEW-TARGET both end with STOP RUN so neither falls
        through (into SWITCH-PARA and ORPHAN respectively) -- the only thing
        under test is ALTER subject-vs-target reference tracking.
        """
        prog = _make_program(
            [
                ("MAIN-LOGIC", [_alter("SWITCH-PARA", "NEW-TARGET"), _stop_run()]),
                ("SWITCH-PARA", [_continue()]),
                ("NEW-TARGET", [_stop_run()]),
                ("ORPHAN", [_continue()]),
            ]
        )
        analyzer = DeadCodeAnalyzer()
        report = analyzer.analyze(prog)

        dead_names = [item.name for item in report.dead_items]
        assert "SWITCH-PARA" in dead_names
        assert "NEW-TARGET" not in dead_names
        assert "ORPHAN" in dead_names

    def test_sections_and_nested_paragraphs(self) -> None:
        """Sections and paragraphs within sections should be detected.

        HELPER-PARA ends with STOP RUN so it doesn't fall through into
        UNUSED-SECTION -- the only thing under test is section/paragraph
        reference tracking, not fall-through.
        """
        prog = _make_program(
            paragraphs=[],
            sections=[
                (
                    "MAIN-SECTION",
                    [
                        ("MAIN-PARA", [_perform("HELPER-PARA")]),
                    ],
                ),
                (
                    "USED-SECTION",
                    [
                        ("HELPER-PARA", [_stop_run()]),
                    ],
                ),
                (
                    "UNUSED-SECTION",
                    [
                        ("DEAD-PARA", [_continue()]),
                    ],
                ),
            ],
        )
        analyzer = DeadCodeAnalyzer()
        report = analyzer.analyze(prog)

        dead_names = [item.name for item in report.dead_items]
        # MAIN-SECTION is the entry point
        assert "MAIN-SECTION" not in dead_names
        assert "MAIN-PARA" not in dead_names  # first para in first section
        # HELPER-PARA is PERFORMed, so USED-SECTION must also not be dead
        # (paragraph referenced -> parent section is considered referenced)
        assert "HELPER-PARA" not in dead_names
        assert "USED-SECTION" not in dead_names
        # UNUSED-SECTION and DEAD-PARA are unreferenced
        assert "UNUSED-SECTION" in dead_names
        assert "DEAD-PARA" in dead_names

    def test_empty_procedure_division(self) -> None:
        """Program with empty PROCEDURE DIVISION returns empty report."""
        loc = SourceLocation(1, 1)
        prog = CobolProgram("EMPTY-PROG", loc)
        proc_div = CobolDivision("PROCEDURE", loc)
        prog.add_division(proc_div)

        analyzer = DeadCodeAnalyzer()
        report = analyzer.analyze(prog)

        assert not report.has_dead_code
        assert report.total_procedures == 0

    def test_no_procedure_division(self) -> None:
        """Program without PROCEDURE DIVISION returns empty report."""
        loc = SourceLocation(1, 1)
        prog = CobolProgram("NO-PROC-PROG", loc)
        id_div = CobolDivision("IDENTIFICATION", loc)
        prog.add_division(id_div)

        analyzer = DeadCodeAnalyzer()
        report = analyzer.analyze(prog)

        assert not report.has_dead_code
        assert report.total_procedures == 0

    def test_case_insensitive_matching(self) -> None:
        """Procedure references should match case-insensitively."""
        prog = _make_program(
            [
                ("main-logic", [_perform("Process-Data")]),
                ("process-data", [_continue()]),
            ]
        )
        analyzer = DeadCodeAnalyzer()
        report = analyzer.analyze(prog)

        assert not report.has_dead_code

    def test_multiple_dead_paragraphs(self) -> None:
        """Multiple dead paragraphs should all be reported.

        MAIN-LOGIC ends with STOP RUN, so DEAD-1 is never fallen into --
        which in turn means the fall-through pass never treats DEAD-1 as
        reachable, so it can't credit DEAD-2 either, and so on down the
        chain. Without the STOP RUN, MAIN-LOGIC falling into DEAD-1 falling
        into DEAD-2 falling into DEAD-3 would make this the exact
        straight-line-program shape that's supposed to be *reachable*, not
        dead code.
        """
        prog = _make_program(
            [
                ("MAIN-LOGIC", [_stop_run()]),
                ("DEAD-1", [_continue()]),
                ("DEAD-2", [_continue()]),
                ("DEAD-3", [_continue()]),
            ]
        )
        analyzer = DeadCodeAnalyzer()
        report = analyzer.analyze(prog)

        assert report.dead_count == 3
        dead_names = {item.name for item in report.dead_items}
        assert dead_names == {"DEAD-1", "DEAD-2", "DEAD-3"}


# ---------------------------------------------------------------------------
# Tests: DeadCodeReport
# ---------------------------------------------------------------------------


class TestDeadCodeReport:
    """Tests for the DeadCodeReport data class."""

    def test_to_dict_format(self) -> None:
        """to_dict() should produce the expected JSON structure."""
        report = DeadCodeReport(
            dead_items=[
                DeadCodeItem("UNUSED-PARA", "PARAGRAPH", SourceLocation(20, 8)),
            ],
            total_procedures=5,
            referenced_procedures=4,
        )
        d = report.to_dict()

        assert "dead_code" in d
        assert "summary" in d
        assert len(d["dead_code"]) == 1
        assert d["dead_code"][0]["name"] == "UNUSED-PARA"
        assert d["dead_code"][0]["type"] == "PARAGRAPH"
        assert d["dead_code"][0]["location"]["line"] == 20
        assert d["summary"]["total_procedures"] == 5
        assert d["summary"]["referenced_procedures"] == 4
        assert d["summary"]["dead_procedures"] == 1

    def test_empty_report(self) -> None:
        """Empty report has correct defaults."""
        report = DeadCodeReport()
        assert not report.has_dead_code
        assert report.dead_count == 0
        assert report.total_procedures == 0


# ---------------------------------------------------------------------------
# Tests: CobolProgram.find_dead_code() convenience method
# ---------------------------------------------------------------------------


# ---------------------------------------------------------------------------
# Tests: Integration with real COBOL parsing
# ---------------------------------------------------------------------------


class TestDeadCodeIntegration:
    """Integration tests using the parser to build the AST."""

    def test_parsed_program_with_dead_code(self) -> None:
        """Parse a real COBOL program and detect dead paragraphs.

        PROCESS-DATA ends with STOP RUN so it doesn't fall through into
        UNUSED-PARA.
        """
        source = """\
       IDENTIFICATION DIVISION.
       PROGRAM-ID. DEADTEST.
       PROCEDURE DIVISION.
       MAIN-LOGIC.
           PERFORM PROCESS-DATA
           STOP RUN.
       PROCESS-DATA.
           DISPLAY "PROCESSING"
           STOP RUN.
       UNUSED-PARA.
           DISPLAY "NEVER CALLED".
"""
        result = parse(source, recovery=FAIL_FAST, filename="deadtest.cbl")
        assert result.ast is not None

        analyzer = DeadCodeAnalyzer()
        report = analyzer.analyze(result.ast)

        dead_names = [item.name for item in report.dead_items]
        assert "UNUSED-PARA" in dead_names
        assert "MAIN-LOGIC" not in dead_names
        assert "PROCESS-DATA" not in dead_names

    def test_parsed_program_all_referenced(self) -> None:
        """Parse a program where all paragraphs are referenced."""
        source = """\
       IDENTIFICATION DIVISION.
       PROGRAM-ID. ALLUSED.
       PROCEDURE DIVISION.
       MAIN-LOGIC.
           PERFORM STEP-1
           PERFORM STEP-2
           STOP RUN.
       STEP-1.
           DISPLAY "STEP 1".
       STEP-2.
           DISPLAY "STEP 2".
"""
        result = parse(source, recovery=FAIL_FAST, filename="allused.cbl")
        assert result.ast is not None

        analyzer = DeadCodeAnalyzer()
        report = analyzer.analyze(result.ast)

        assert not report.has_dead_code

    def test_parsed_program_perform_thru(self) -> None:
        """PERFORM THRU should mark all paragraphs in range as referenced.

        INIT-END ends with STOP RUN so it doesn't fall through into
        ORPHAN-PARA.
        """
        source = """\
       IDENTIFICATION DIVISION.
       PROGRAM-ID. THRUTEST.
       PROCEDURE DIVISION.
       MAIN-LOGIC.
           PERFORM INIT-START THRU INIT-END
           STOP RUN.
       INIT-START.
           DISPLAY "START".
       INIT-MIDDLE.
           DISPLAY "MIDDLE".
       INIT-END.
           DISPLAY "END"
           STOP RUN.
       ORPHAN-PARA.
           DISPLAY "ORPHAN".
"""
        result = parse(source, recovery=FAIL_FAST, filename="thrutest.cbl")
        assert result.ast is not None

        analyzer = DeadCodeAnalyzer()
        report = analyzer.analyze(result.ast)

        dead_names = [item.name for item in report.dead_items]
        assert "INIT-START" not in dead_names
        assert "INIT-MIDDLE" not in dead_names
        assert "INIT-END" not in dead_names
        assert "ORPHAN-PARA" in dead_names

    def test_top_level_paragraph_before_section_stays_first_in_order(self) -> None:
        """A paragraph before the first SECTION must stay first in physical
        (source) order, not be reordered after all section-owned paragraphs.

        Regression test: ``_collect_procedures`` used to append all
        section-owned paragraphs before top-level paragraphs, so a program
        that legally mixes the two (paragraphs before the first SECTION)
        ended up with an ``_ordered_procedures`` list that no longer matched
        source order. That corrupted entry-point detection (``[0]`` became
        the wrong procedure) since the analyzer always treats the first
        entry as the referenced program entry point.
        """
        source = """\
       IDENTIFICATION DIVISION.
       PROGRAM-ID. TESTPROG.
       PROCEDURE DIVISION.
       INIT-PARA.
           DISPLAY 'INIT'.
       MAIN-SECTION SECTION.
       FIRST-PARA.
           DISPLAY 'FIRST'.
           STOP RUN.
"""
        result = parse(source, recovery=FAIL_FAST, filename="mixedorder.cbl")
        assert result.ast is not None

        analyzer = DeadCodeAnalyzer()
        report = analyzer.analyze(result.ast)

        assert analyzer._ordered_procedures == [
            "INIT-PARA",
            "MAIN-SECTION",
            "FIRST-PARA",
        ]
        # INIT-PARA is the entry point (first in source order), so it must
        # not be reported as dead code even though nothing PERFORMs it.
        dead_names = [item.name for item in report.dead_items]
        assert "INIT-PARA" not in dead_names

    def test_duplicate_name_across_top_level_and_section_not_double_counted(
        self,
    ) -> None:
        """A name reused both as a top-level paragraph and a section-owned
        paragraph is two procedures (issue #258), each recorded once in
        ``_ordered_procedures`` in source order, the section-owned one
        qualified.

        Regression test: interleaving top-level paragraphs and section-owned
        paragraphs by source line (the fix for the mixed-order bug above)
        made the existing dedup guard order-dependent -- it previously only
        guarded the top-level-paragraph branch, which was safe when sections
        were always collected first. Once collection order can put a
        top-level occurrence before a section-owned occurrence of the same
        name, an unguarded section branch would append it a second time.
        """
        source = """\
       IDENTIFICATION DIVISION.
       PROGRAM-ID. DUPTEST.
       PROCEDURE DIVISION.
       DUP-NAME.
           DISPLAY 'TOP-LEVEL'.
       MAIN-SECTION SECTION.
       DUP-NAME.
           DISPLAY 'IN-SECTION'.
           STOP RUN.
"""
        result = parse(source, recovery=FAIL_FAST, filename="duptest.cbl")
        assert result.ast is not None

        analyzer = DeadCodeAnalyzer()
        report = analyzer.analyze(result.ast)

        assert analyzer._ordered_procedures == [
            "DUP-NAME",
            "MAIN-SECTION",
            "DUP-NAME OF MAIN-SECTION",
        ]
        assert report.total_procedures == 3

    def test_duplicate_name_across_top_level_paragraph_and_section_header(
        self,
    ) -> None:
        """A name reused as a top-level paragraph and later as a SECTION
        header must be recorded once, and the SECTION's own paragraphs must
        still be tracked under it.

        Regression test: the SECTION-registration branch (unlike the
        paragraph branches) had no dedup guard at all, so a same-named
        top-level paragraph occurring earlier in source would be silently
        overwritten and duplicated in ``_ordered_procedures`` when the
        SECTION was collected. Also verifies ``_section_paragraphs`` is
        still populated for the section even when its own header
        registration was skipped due to the collision, so the paragraph
        loop's ``.append()`` doesn't KeyError.
        """
        source = """\
       IDENTIFICATION DIVISION.
       PROGRAM-ID. DUPTEST2.
       PROCEDURE DIVISION.
       DUP-NAME.
           DISPLAY 'TOP-LEVEL'.
       DUP-NAME SECTION.
       FIRST-PARA.
           DISPLAY 'FIRST'.
           STOP RUN.
"""
        result = parse(source, recovery=FAIL_FAST, filename="duptest2.cbl")
        assert result.ast is not None

        analyzer = DeadCodeAnalyzer()
        report = analyzer.analyze(result.ast)

        assert analyzer._ordered_procedures == ["DUP-NAME", "FIRST-PARA"]
        assert report.total_procedures == 2
        assert analyzer._section_paragraphs["DUP-NAME"] == ["FIRST-PARA"]

    def test_goto_depending_target_sharing_name_with_variable(self) -> None:
        """A computed GO TO target that shares its name with the DEPENDING
        ON variable must still be marked referenced, not just filtered out.
        """
        # PARA-A and RUN-FLAG each end in STOP RUN so neither is reachable
        # via fall-through -- the only thing that can mark RUN-FLAG
        # referenced is the computed GO TO's own target list, keeping this
        # a precise regression test for the operand-filtering bug (as
        # opposed to also being satisfiable by fall-through crediting).
        source = """\
       IDENTIFICATION DIVISION.
       PROGRAM-ID. GOTOSHARE.
       PROCEDURE DIVISION.
       MAIN-LOGIC.
           GO TO PARA-A RUN-FLAG DEPENDING ON RUN-FLAG
           STOP RUN.
       PARA-A.
           DISPLAY "A"
           STOP RUN.
       RUN-FLAG.
           DISPLAY "FLAG".
"""
        result = parse(source, recovery=FAIL_FAST, filename="gotoshare.cbl")
        assert result.ast is not None

        analyzer = DeadCodeAnalyzer()
        report = analyzer.analyze(result.ast)

        dead_names = [item.name for item in report.dead_items]
        assert "RUN-FLAG" not in dead_names
        assert "PARA-A" not in dead_names
