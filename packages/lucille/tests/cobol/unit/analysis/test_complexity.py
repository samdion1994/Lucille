"""Tests for ComplexityAnalyzer (complexity.py).

Covers:
- Straight-line paragraph = complexity 1
- IF (with/without ELSE) adds exactly one decision
- Nested IF increases max_nesting_depth
- EVALUATE counts WHEN arms, excludes WHEN OTHER
- SEARCH counts WHEN arms
- Loop-form PERFORM (UNTIL/TIMES/VARYING) adds a decision; simple PERFORM does not
- Exception-handling clause pairs (AT END / NOT AT END, ...) add one decision
- AND/OR only affects extended_complexity, not cyclomatic_complexity
- GO TO count / goto_density on the program summary
- Fan-in / fan-out derived from real PERFORM/GO TO edges
- SECTION procedures report trivial complexity
- Threshold-based rating and report serialization shape
"""

from lucille.cobol.analysis.complexity import (
    ComplexityAnalyzer,
    ComplexityThresholds,
)
from tests.cobol._builders import FAIL_FAST, parse

HEADER = """\
       IDENTIFICATION DIVISION.
       PROGRAM-ID. COMPLEXTEST.
       DATA DIVISION.
       WORKING-STORAGE SECTION.
       01 WS-A PIC 9 VALUE 0.
       01 WS-B PIC 9 VALUE 0.
       01 WS-C PIC 9 VALUE 0.
       01 WS-EOF PIC X VALUE 'N'.
       01 WS-IDX PIC 9 VALUE 0.
"""


def _analyze(source: str):
    result = parse(source, recovery=FAIL_FAST, filename="complextest.cbl")
    assert result.ast is not None, result.errors
    return ComplexityAnalyzer().analyze(result.ast)


def _proc(report, name: str):
    matches = [p for p in report.procedures if p.name == name]
    assert matches, f"{name} not found in {[p.name for p in report.procedures]}"
    return matches[0]


class TestStraightLine:
    def test_straight_line_paragraph_is_complexity_one(self) -> None:
        source = (
            HEADER
            + """\
       PROCEDURE DIVISION.
       MAIN-PARA.
           DISPLAY "HELLO"
           MOVE 1 TO WS-A
           STOP RUN.
"""
        )
        report = _analyze(source)
        proc = _proc(report, "MAIN-PARA")
        assert proc.cyclomatic_complexity == 1
        assert proc.extended_complexity == 1
        assert proc.max_nesting_depth == 0
        assert proc.rating == "LOW"


class TestIf:
    def test_if_without_else_adds_one_decision(self) -> None:
        source = (
            HEADER
            + """\
       PROCEDURE DIVISION.
       MAIN-PARA.
           IF WS-A = 1
               DISPLAY "ONE"
           END-IF
           STOP RUN.
"""
        )
        proc = _proc(_analyze(source), "MAIN-PARA")
        assert proc.cyclomatic_complexity == 2

    def test_if_with_else_still_adds_one_decision(self) -> None:
        source = (
            HEADER
            + """\
       PROCEDURE DIVISION.
       MAIN-PARA.
           IF WS-A = 1
               DISPLAY "ONE"
           ELSE
               DISPLAY "NOT ONE"
           END-IF
           STOP RUN.
"""
        )
        proc = _proc(_analyze(source), "MAIN-PARA")
        assert proc.cyclomatic_complexity == 2

    def test_nested_if_increases_complexity_and_depth(self) -> None:
        source = (
            HEADER
            + """\
       PROCEDURE DIVISION.
       MAIN-PARA.
           IF WS-A = 1
               IF WS-B = 2
                   DISPLAY "BOTH"
               END-IF
           END-IF
           STOP RUN.
"""
        )
        proc = _proc(_analyze(source), "MAIN-PARA")
        assert proc.cyclomatic_complexity == 3
        assert proc.max_nesting_depth == 2


class TestEvaluate:
    def test_evaluate_counts_when_arms_excludes_when_other(self) -> None:
        source = (
            HEADER
            + """\
       PROCEDURE DIVISION.
       MAIN-PARA.
           EVALUATE WS-A
               WHEN 1
                   DISPLAY "ONE"
               WHEN 2
                   DISPLAY "TWO"
               WHEN 3
                   DISPLAY "THREE"
               WHEN OTHER
                   DISPLAY "OTHER"
           END-EVALUATE
           STOP RUN.
"""
        )
        proc = _proc(_analyze(source), "MAIN-PARA")
        # base 1 + 3 WHEN arms (WHEN OTHER excluded)
        assert proc.cyclomatic_complexity == 4

    def test_evaluate_without_when_other(self) -> None:
        source = (
            HEADER
            + """\
       PROCEDURE DIVISION.
       MAIN-PARA.
           EVALUATE WS-A
               WHEN 1
                   DISPLAY "ONE"
               WHEN 2
                   DISPLAY "TWO"
           END-EVALUATE
           STOP RUN.
"""
        )
        proc = _proc(_analyze(source), "MAIN-PARA")
        assert proc.cyclomatic_complexity == 3


class TestSearch:
    def test_search_counts_when_arms(self) -> None:
        source = (
            HEADER
            + """\
       DATA DIVISION.
       WORKING-STORAGE SECTION.
       01 WS-TABLE.
           05 WS-ENTRY OCCURS 5 TIMES INDEXED BY WS-IX PIC 9.
       PROCEDURE DIVISION.
       MAIN-PARA.
           SEARCH WS-ENTRY
               WHEN WS-ENTRY(WS-IX) = 1
                   DISPLAY "FOUND"
           END-SEARCH
           STOP RUN.
"""
        )
        proc = _proc(_analyze(source), "MAIN-PARA")
        assert proc.cyclomatic_complexity == 2


class TestPerformLoop:
    def test_simple_perform_target_does_not_add_decision(self) -> None:
        source = (
            HEADER
            + """\
       PROCEDURE DIVISION.
       MAIN-PARA.
           PERFORM WORK-PARA
           STOP RUN.
       WORK-PARA.
           DISPLAY "WORKING".
"""
        )
        proc = _proc(_analyze(source), "MAIN-PARA")
        assert proc.cyclomatic_complexity == 1

    def test_perform_until_adds_one_decision(self) -> None:
        source = (
            HEADER
            + """\
       PROCEDURE DIVISION.
       MAIN-PARA.
           PERFORM UNTIL WS-EOF = 'Y'
               DISPLAY "LOOPING"
               MOVE 'Y' TO WS-EOF
           END-PERFORM
           STOP RUN.
"""
        )
        proc = _proc(_analyze(source), "MAIN-PARA")
        assert proc.cyclomatic_complexity == 2

    def test_perform_times_adds_one_decision(self) -> None:
        source = (
            HEADER
            + """\
       PROCEDURE DIVISION.
       MAIN-PARA.
           PERFORM 3 TIMES
               DISPLAY "LOOPING"
           END-PERFORM
           STOP RUN.
"""
        )
        proc = _proc(_analyze(source), "MAIN-PARA")
        assert proc.cyclomatic_complexity == 2

    def test_perform_varying_adds_one_decision(self) -> None:
        source = (
            HEADER
            + """\
       PROCEDURE DIVISION.
       MAIN-PARA.
           PERFORM VARYING WS-IDX FROM 1 BY 1 UNTIL WS-IDX > 3
               DISPLAY "LOOPING"
           END-PERFORM
           STOP RUN.
"""
        )
        proc = _proc(_analyze(source), "MAIN-PARA")
        assert proc.cyclomatic_complexity == 2


class TestExceptionClauses:
    def test_on_size_error_adds_one_decision(self) -> None:
        source = (
            HEADER
            + """\
       PROCEDURE DIVISION.
       MAIN-PARA.
           ADD 1 TO WS-A
               ON SIZE ERROR
                   DISPLAY "OVERFLOW"
           END-ADD
           STOP RUN.
"""
        )
        proc = _proc(_analyze(source), "MAIN-PARA")
        assert proc.cyclomatic_complexity == 2

    def test_on_size_error_and_not_on_size_error_are_one_decision(self) -> None:
        # One binary outcome, like IF ... ELSE (#553).
        source = (
            HEADER
            + """\
       PROCEDURE DIVISION.
       MAIN-PARA.
           ADD 1 TO WS-A
               ON SIZE ERROR
                   DISPLAY "OVERFLOW"
               NOT ON SIZE ERROR
                   DISPLAY "OK"
           END-ADD
           STOP RUN.
"""
        )
        proc = _proc(_analyze(source), "MAIN-PARA")
        assert proc.cyclomatic_complexity == 2

    def test_at_end_clause_adds_one_decision(self) -> None:
        source = (
            HEADER
            + """\
       ENVIRONMENT DIVISION.
       INPUT-OUTPUT SECTION.
       FILE-CONTROL.
           SELECT SEQ-FILE ASSIGN TO "SEQFILE"
               ORGANIZATION IS SEQUENTIAL.
       DATA DIVISION.
       FILE SECTION.
       FD SEQ-FILE.
       01 SEQ-RECORD PIC X(20).
       PROCEDURE DIVISION.
       MAIN-PARA.
           OPEN INPUT SEQ-FILE
           READ SEQ-FILE
               AT END MOVE 'Y' TO WS-EOF
           END-READ
           CLOSE SEQ-FILE
           STOP RUN.
"""
        )
        proc = _proc(_analyze(source), "MAIN-PARA")
        assert proc.cyclomatic_complexity == 2


class TestExtendedComplexity:
    def test_and_or_only_affects_extended_complexity(self) -> None:
        source = (
            HEADER
            + """\
       PROCEDURE DIVISION.
       MAIN-PARA.
           IF WS-A = 1 AND WS-B = 2 OR WS-C = 3
               DISPLAY "MATCH"
           END-IF
           STOP RUN.
"""
        )
        proc = _proc(_analyze(source), "MAIN-PARA")
        assert proc.cyclomatic_complexity == 2
        # 2 boolean operators (AND, OR) on top of the base IF decision
        assert proc.extended_complexity == 4

    def test_no_boolean_operators_keeps_extended_equal_to_cyclomatic(self) -> None:
        source = (
            HEADER
            + """\
       PROCEDURE DIVISION.
       MAIN-PARA.
           IF WS-A = 1
               DISPLAY "ONE"
           END-IF
           STOP RUN.
"""
        )
        proc = _proc(_analyze(source), "MAIN-PARA")
        assert proc.extended_complexity == proc.cyclomatic_complexity


class TestGotoAndDensity:
    def test_goto_count_and_density(self) -> None:
        source = (
            HEADER
            + """\
       PROCEDURE DIVISION.
       MAIN-PARA.
           DISPLAY "A"
           GO TO END-PARA.
       END-PARA.
           DISPLAY "B"
           STOP RUN.
"""
        )
        report = _analyze(source)
        proc = _proc(report, "MAIN-PARA")
        assert proc.goto_count == 1
        assert report.goto_density > 0


class TestGotoDependingOn:
    """Regression for #263: GO TO ... DEPENDING ON is a multi-way branch."""

    def test_goto_depending_on_adds_one_decision_per_target(self) -> None:
        source = (
            HEADER
            + """\
       PROCEDURE DIVISION.
       P-GOD.
           GO TO P-ONE P-TWO P-THREE DEPENDING ON WS-A.
           GOBACK.
       P-ONE.
           DISPLAY "1".
       P-TWO.
           DISPLAY "2".
       P-THREE.
           DISPLAY "3".
"""
        )
        report = _analyze(source)
        proc = _proc(report, "P-GOD")
        assert proc.cyclomatic_complexity == 4
        assert proc.extended_complexity == 4
        # GO TO opens no block: nesting depth is unchanged.
        assert proc.max_nesting_depth == 0

    def test_plain_goto_adds_no_decision(self) -> None:
        source = (
            HEADER
            + """\
       PROCEDURE DIVISION.
       P-GO.
           GO TO P-ONE.
       P-ONE.
           DISPLAY "1".
"""
        )
        report = _analyze(source)
        assert _proc(report, "P-GO").cyclomatic_complexity == 1


class TestFanInOut:
    def test_fan_in_and_fan_out_from_perform_edges(self) -> None:
        source = (
            HEADER
            + """\
       PROCEDURE DIVISION.
       MAIN-PARA.
           PERFORM WORK-PARA-A
           PERFORM WORK-PARA-B
           STOP RUN.
       WORK-PARA-A.
           PERFORM WORK-PARA-B.
       WORK-PARA-B.
           DISPLAY "SHARED".
"""
        )
        report = _analyze(source)
        main_para = _proc(report, "MAIN-PARA")
        work_b = _proc(report, "WORK-PARA-B")
        assert main_para.fan_out == 2
        # WORK-PARA-B is performed by both MAIN-PARA and WORK-PARA-A
        assert work_b.fan_in == 2


class TestSectionsAndRatings:
    def test_section_reports_trivial_complexity(self) -> None:
        source = (
            HEADER
            + """\
       PROCEDURE DIVISION.
       MAIN-SECTION SECTION.
       MAIN-PARA.
           IF WS-A = 1
               DISPLAY "ONE"
           END-IF
           STOP RUN.
"""
        )
        report = _analyze(source)
        section = _proc(report, "MAIN-SECTION")
        assert section.procedure_type == "SECTION"
        assert section.cyclomatic_complexity == 1
        assert section.extended_complexity == 1
        assert section.max_nesting_depth == 0

    def test_custom_thresholds_change_rating(self) -> None:
        source = (
            HEADER
            + """\
       PROCEDURE DIVISION.
       MAIN-PARA.
           IF WS-A = 1
               DISPLAY "ONE"
           END-IF
           STOP RUN.
"""
        )
        result = parse(source, recovery=FAIL_FAST, filename="complextest.cbl")
        assert result.ast is not None
        thresholds = ComplexityThresholds(moderate=1, high=3)
        report = ComplexityAnalyzer(thresholds=thresholds).analyze(result.ast)
        proc = _proc(report, "MAIN-PARA")
        assert proc.cyclomatic_complexity == 2
        assert proc.rating == "MODERATE"


class TestReportSerialization:
    def test_to_dict_shape(self) -> None:
        source = (
            HEADER
            + """\
       PROCEDURE DIVISION.
       MAIN-PARA.
           IF WS-A = 1
               DISPLAY "ONE"
           END-IF
           STOP RUN.
"""
        )
        report = _analyze(source)
        data = report.to_dict()
        assert data["program_name"] == "COMPLEXTEST"
        assert "procedures" in data
        assert "thresholds" in data
        summary = data["summary"]
        for key in (
            "procedure_count",
            "total_complexity",
            "max_complexity",
            "mean_complexity",
            "moderate_count",
            "high_count",
            "goto_density",
        ):
            assert key in summary

    def test_procedure_to_dict_shape(self) -> None:
        source = (
            HEADER
            + """\
       PROCEDURE DIVISION.
       MAIN-PARA.
           DISPLAY "HELLO"
           STOP RUN.
"""
        )
        report = _analyze(source)
        proc_dict = report.procedures[0].to_dict()
        for key in (
            "name",
            "type",
            "location",
            "cyclomatic_complexity",
            "extended_complexity",
            "max_nesting_depth",
            "statement_count",
            "goto_count",
            "fan_in",
            "fan_out",
            "rating",
        ):
            assert key in proc_dict


class TestNoProcedureDivision:
    def test_missing_procedure_division_returns_empty_report(self) -> None:
        from lucille.cobol.models.ast_base import SourceLocation
        from lucille.cobol.models.program import CobolProgram

        prog = CobolProgram("EMPTY", SourceLocation(1, 1))
        report = ComplexityAnalyzer().analyze(prog)
        assert report.procedures == []
        assert report.total_complexity == 0
        assert report.mean_complexity == 0.0


def _parse(source: str):
    result = parse(source, recovery=FAIL_FAST)
    assert not result.errors, result.errors
    return result.ast


def _program(procedure: str, working_storage: str = "") -> str:
    return (
        "       IDENTIFICATION DIVISION.\n"
        "       PROGRAM-ID. T1.\n"
        "       DATA DIVISION.\n"
        "       WORKING-STORAGE SECTION.\n"
        f"{working_storage}"
        "       PROCEDURE DIVISION.\n"
        f"{procedure}"
    )


# ---------------------------------------------------------------------------
# complexity
# ---------------------------------------------------------------------------

_COMPLEXITY_WS = (
    "       01 WS-A PIC 9.\n"
    "       01 WS-B PIC 9.\n"
    "       01 WS-F PIC X.\n"
    "          88 WS-FLAG VALUE 'Y'.\n"
    "       01 WS-TAB.\n"
    "          05 WS-T PIC 9 OCCURS 5 INDEXED BY IX.\n"
)


def _extended(body: str) -> int:
    ast = _parse(
        _program(f"       MAIN-PARA.\n{body}           STOP RUN.\n", _COMPLEXITY_WS)
    )
    return ComplexityAnalyzer().analyze(ast).procedures[0].extended_complexity


def test_extended_complexity_counts_evaluate_true_when_and_or():
    body = (
        "           EVALUATE TRUE\n"
        "             WHEN WS-A = 1 AND WS-B = 2 DISPLAY 'A'\n"
        "           END-EVALUATE\n"
    )
    assert _extended(body) == 3  # 1 + one WHEN + one AND


def test_extended_complexity_counts_search_when_and_or():
    body = (
        "           SEARCH WS-T WHEN WS-T (IX) = 1 AND WS-A = 2 DISPLAY 'F'\n"
        "           END-SEARCH\n"
    )
    assert _extended(body) == 3


def test_extended_complexity_ignores_quoted_and_or_in_search_condition():
    body = (
        "           SEARCH WS-T WHEN WS-T (IX) = 'A OR B' DISPLAY 'F'\n"
        "           END-SEARCH\n"
    )
    assert _extended(body) == 2


def test_extended_complexity_does_not_count_unary_not():
    body = "           IF NOT WS-FLAG DISPLAY 'X' END-IF\n"
    assert _extended(body) == 2


def _ast(source: str):
    result = parse(source, recovery=FAIL_FAST)
    assert result.ast is not None, result.errors
    return result.ast


# ---------------------------------------------------------------------------
# program_flow: sentences before the first paragraph are the entry
# ---------------------------------------------------------------------------

LEADING = """       IDENTIFICATION DIVISION.
       PROGRAM-ID. T.
       DATA DIVISION.
       WORKING-STORAGE SECTION.
       01 X PIC 9.
       PROCEDURE DIVISION.
           IF X = 1 PERFORM P2 END-IF
           STOP RUN.
       P1.
           DISPLAY 'A'
           STOP RUN.
       P2.
           DISPLAY 'B'.
"""


def test_leading_sentences_complexity_counts_their_decisions():
    report = ComplexityAnalyzer().analyze(_ast(LEADING))
    by_name = {p.name: p for p in report.procedures}
    assert by_name["PROCEDURE DIVISION"].cyclomatic_complexity == 2
    assert by_name["PROCEDURE DIVISION"].fan_out == 1


def test_section_leading_sentences_count_toward_section_complexity():
    source = """       IDENTIFICATION DIVISION.
       PROGRAM-ID. T.
       DATA DIVISION.
       WORKING-STORAGE SECTION.
       01 X PIC 9.
       PROCEDURE DIVISION.
       MAIN-S SECTION.
           IF X = 1 DISPLAY 'A' END-IF
           IF X = 2 DISPLAY 'B' END-IF
           STOP RUN.
       P1.
           DISPLAY 'Z'.
"""
    report = ComplexityAnalyzer().analyze(_ast(source))
    by_name = {p.name: p for p in report.procedures}
    assert by_name["MAIN-S"].cyclomatic_complexity == 3
    assert by_name["P1"].cyclomatic_complexity == 1


# Regression tests for issue #553: a clause and its NOT- twin are one decision.
#
# ``ComplexityAnalyzer`` added +1 per present exception-handling clause, so
# ``READ F AT END ... NOT AT END ...`` (and the ON SIZE ERROR / ON EXCEPTION
# pairs) scored 3 where ``IF ... ELSE`` scores 2, and a SEARCH scored one more
# for an AT END body although its not-found path exists without one. A pair
# now adds 1 whether one or both bodies are written; SEARCH's AT END adds
# nothing.

_SOURCE = """\
       IDENTIFICATION DIVISION.
       PROGRAM-ID. CC.
       ENVIRONMENT DIVISION.
       INPUT-OUTPUT SECTION.
       FILE-CONTROL.
           SELECT F ASSIGN TO 'F'.
       DATA DIVISION.
       FILE SECTION.
       FD F.
       01 R PIC X.
       WORKING-STORAGE SECTION.
       01 A PIC 9.
       01 K PIC 9.
       01 T.
          05 E PIC 9 OCCURS 5 INDEXED BY IX.
       PROCEDURE DIVISION.
       P-IF.
           IF A = 1 DISPLAY 'Y' ELSE DISPLAY 'N' END-IF.
       P-READ1.
           READ F AT END DISPLAY 'E' END-READ.
       P-READ2.
           READ F AT END DISPLAY 'E' NOT AT END DISPLAY 'N' END-READ.
       P-NOTONLY.
           READ F NOT AT END DISPLAY 'N' END-READ.
       P-ADD.
           ADD 1 TO A ON SIZE ERROR DISPLAY 'S'
              NOT ON SIZE ERROR DISPLAY 'K' END-ADD.
       P-CALL.
           CALL 'X' ON EXCEPTION DISPLAY 'X'
              NOT ON EXCEPTION DISPLAY 'Y' END-CALL.
       P-EVAL.
           EVALUATE A WHEN 1 DISPLAY '1' WHEN OTHER DISPLAY 'O'
           END-EVALUATE.
       P-SRCH1.
           SEARCH E AT END DISPLAY 'NF'
              WHEN E(IX) = K DISPLAY 'F'
           END-SEARCH.
       P-SRCH2.
           SEARCH E
              WHEN E(IX) = K DISPLAY 'F'
           END-SEARCH.
       P-NESTED.
           READ F AT END
                   IF A = 1 DISPLAY 'Y' END-IF
               NOT AT END
                   IF A = 2 DISPLAY 'Z' END-IF
           END-READ
           STOP RUN.
"""


def _scores() -> dict[str, int]:
    result = parse(_SOURCE, recovery=FAIL_FAST, filename="cc.cbl")
    assert result.ast is not None
    report = ComplexityAnalyzer().analyze(result.ast)
    return {p.name: p.cyclomatic_complexity for p in report.procedures}


def test_clause_pairs_score_like_if_else_issue_553() -> None:
    scores = _scores()
    for name in ("P-IF", "P-READ1", "P-READ2", "P-NOTONLY", "P-ADD", "P-CALL"):
        assert scores[name] == 2, name
    assert scores["P-EVAL"] == 2


def test_search_at_end_adds_nothing_issue_553() -> None:
    scores = _scores()
    assert scores["P-SRCH1"] == scores["P-SRCH2"] == 2


def test_both_clause_bodies_are_still_walked_issue_553() -> None:
    # One decision for the pair, plus each IF inside either body.
    assert _scores()["P-NESTED"] == 4


# Regression tests for issue #514: PERFORM VARYING ... AFTER is nested loops.
#
# Each AFTER phrase is a loop nested inside the previous one, with its own
# UNTIL test, so ``PERFORM VARYING A ... AFTER B ...`` is the same control
# flow as an inline PERFORM VARYING B inside a PERFORM VARYING A. The AFTER
# form scored one decision and one nesting level; it now scores what the
# nested form scores.

_SOURCE_2 = """\
       IDENTIFICATION DIVISION.
       PROGRAM-ID. CX1.
       DATA DIVISION.
       WORKING-STORAGE SECTION.
       01 A PIC 9.
       01 B PIC 9.
       01 C PIC 9.
       PROCEDURE DIVISION.
       P-AFTER.
           PERFORM VARYING A FROM 1 BY 1 UNTIL A > 3
              AFTER B FROM 1 BY 1 UNTIL B > 3
              DISPLAY A
           END-PERFORM.
       P-NESTED.
           PERFORM VARYING A FROM 1 BY 1 UNTIL A > 3
              PERFORM VARYING B FROM 1 BY 1 UNTIL B > 3
                 DISPLAY A
              END-PERFORM
           END-PERFORM.
       P-AFTER2.
           PERFORM VARYING A FROM 1 BY 1 UNTIL A > 3
              AFTER B FROM 1 BY 1 UNTIL B > 3
              AFTER C FROM 1 BY 1 UNTIL C > 3
              IF A = B DISPLAY A END-IF
           END-PERFORM.
       P-OUT.
           PERFORM P-NESTED VARYING A FROM 1 BY 1 UNTIL A > 3
              AFTER B FROM 1 BY 1 UNTIL B > 3
           STOP RUN.
"""


def _scores_2() -> dict[str, tuple[int, int]]:
    result = parse(_SOURCE_2, recovery=FAIL_FAST, filename="cx1.cbl")
    assert result.ast is not None
    report = ComplexityAnalyzer().analyze(result.ast)
    return {
        p.name: (p.cyclomatic_complexity, p.max_nesting_depth)
        for p in report.procedures
    }


def test_after_form_scores_like_nested_loops_issue_514() -> None:
    scores = _scores_2()
    assert scores["P-AFTER"] == scores["P-NESTED"] == (3, 2)


def test_each_after_phrase_adds_a_decision_and_a_level_issue_514() -> None:
    # Three loops, then an IF inside the innermost one.
    assert _scores_2()["P-AFTER2"] == (5, 4)


def test_out_of_line_varying_after_issue_514() -> None:
    assert _scores_2()["P-OUT"] == (3, 2)


_HEAD = """\
       IDENTIFICATION DIVISION.
       PROGRAM-ID. P18.
       ENVIRONMENT DIVISION.
       INPUT-OUTPUT SECTION.
       FILE-CONTROL.
           SELECT IN-F ASSIGN TO 'IN' FILE STATUS IS WS-FS.
           SELECT OUT-F ASSIGN TO 'OUT' FILE STATUS IS WS-FS.
       DATA DIVISION.
       FILE SECTION.
       FD IN-F.
       01 IN-R PIC X(10).
       FD OUT-F.
       01 OUT-R PIC X(10).
       WORKING-STORAGE SECTION.
       01 WS-FS PIC XX.
       PROCEDURE DIVISION.
       DECLARATIVES.
       ERR-SEC SECTION.
           USE AFTER STANDARD ERROR PROCEDURE ON IN-F.
       ERR-PARA.
           DISPLAY 'IO ERROR ' WS-FS
           PERFORM LOG-IT.
       LOG-IT.
           DISPLAY 'LOGGED'.
"""

_SECOND = """\
       OUT-ERR SECTION.
           USE AFTER STANDARD ERROR PROCEDURE ON OUT-F.
       OUT-PARA.
           DISPLAY 'OUT ERROR'.
"""

_TAIL = """\
       END DECLARATIVES.
       MAIN SECTION.
       MAIN-PARA.
           OPEN INPUT IN-F
           STOP RUN.
"""

_TWO = _HEAD + _SECOND + _TAIL


def test_main_has_no_fan_in_issue_533() -> None:
    result = parse(_TWO, recovery=FAIL_FAST, filename="p18.cbl")
    assert result.ast is not None
    report = ComplexityAnalyzer().analyze(result.ast)
    main = next(p for p in report.procedures if p.name == "MAIN")
    assert main.fan_in == 0


def _parse_2(source: str):
    result = parse(source, recovery=FAIL_FAST)
    assert result.ast is not None
    return result.ast


class TestA8SameNamedParagraphs:
    def test_same_named_paragraphs_measured_separately(self):
        ast = _parse_2("""       IDENTIFICATION DIVISION.
       PROGRAM-ID. SAMENAME.
       DATA DIVISION.
       WORKING-STORAGE SECTION.
       01 WS-A PIC 9.
       PROCEDURE DIVISION.
       SEC-ONE SECTION.
       DO-WORK.
           DISPLAY 'ONE'.
       SEC-TWO SECTION.
       DO-WORK.
           IF WS-A = 1
              IF WS-A = 1
                 IF WS-A = 1
                    DISPLAY 'DEEP'
                 END-IF
              END-IF
           END-IF.
           STOP RUN.
""")
        report = ComplexityAnalyzer().analyze(ast)
        by_key = {p.qualified_name: p for p in report.procedures if p.name == "DO-WORK"}
        # Issue #258: each same-named paragraph is its own flow node now, so
        # each is measured on its own body rather than both summed into one.
        assert set(by_key) == {"DO-WORK OF SEC-ONE", "DO-WORK OF SEC-TWO"}
        assert by_key["DO-WORK OF SEC-ONE"].cyclomatic_complexity == 1
        assert by_key["DO-WORK OF SEC-TWO"].cyclomatic_complexity == 4
        assert by_key["DO-WORK OF SEC-TWO"].max_nesting_depth == 3
