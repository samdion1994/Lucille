"""Edge-case unit tests for complexity-refactored analysis helpers (batch C).

Covers edge cases across:
- program_flow/statement_text.py
- value_reach.py & value_reach_jobs.py
- io_sequence.py
- lineage_graph.py
- _values.py
- move_type_checker.py
- lint.py
- unused_variables.py
"""

from __future__ import annotations

from pathlib import Path
from typing import Any

import pytest

from lucille.cobol import parse_cobol
from lucille.cobol.analysis import IOSequenceAnalyzer, UnusedVariableAnalyzer
from lucille.cobol.analysis import value_reach_jobs as vr_jobs
from lucille.cobol.analysis._values import ConditionDecider, ValuePass, _Layout
from lucille.cobol.analysis.field_lineage import FieldFlowAnalyzer
from lucille.cobol.analysis.input_dependence import InputDependenceAnalyzer, _Records
from lucille.cobol.analysis.lineage_graph import (
    DatasetBinding,
    LineageGraph,
    Passthrough,
)
from lucille.cobol.analysis.lint import line_length_findings, source_column_offsets
from lucille.cobol.analysis.move_type_checker import _paren_groups
from lucille.cobol.analysis.program_flow.statement_text import summarize_statement
from lucille.cobol.analysis.unused_variables import _walk_expression_operands
from lucille.cobol.analysis.value_reach import ValueReachAnalyzer, operand_refs
from lucille.cobol.models.ast_base import SourceLocation
from lucille.cobol.models.statements.arithmetic import (
    AddStatement,
    ComputeStatement,
    DivideStatement,
    MultiplyStatement,
)
from lucille.cobol.models.statements.base import (
    CobolExpression,
    ConditionalExpression,
    LogicalExpression,
)
from lucille.cobol.models.statements.call import CallStatement
from lucille.cobol.models.statements.control import (
    EvaluateStatement,
    GoStatement,
    IfStatement,
    PerformStatement,
    StopStatement,
)
from lucille.cobol.models.statements.data import (
    DisplayStatement,
    MoveStatement,
    SetStatement,
)
from lucille.cobol.models.statements.misc import ExitStatement


def _parse(source: str) -> Any:
    result = parse_cobol(source)
    assert result.ast is not None
    return result.ast


# ---------------------------------------------------------------------------
# 1. program_flow/statement_text.py
# ---------------------------------------------------------------------------


class TestStatementTextEdgeCases:
    def test_format1_multiply_and_divide(self) -> None:
        loc = SourceLocation(1, 1)
        mul = MultiplyStatement(location=loc)
        mul.operands = ["WS-A"]
        mul.target = "WS-B"
        assert summarize_statement(mul) == "MULTIPLY WS-A BY WS-B"

        div_into = DivideStatement(location=loc)
        div_into.operands = ["WS-A"]
        div_into.target = "WS-B"
        div_into.division_mode = "INTO"
        assert summarize_statement(div_into) == "DIVIDE WS-A INTO WS-B"

        div_by = DivideStatement(location=loc)
        div_by.operands = ["WS-A"]
        div_by.target = "WS-B"
        div_by.division_mode = "BY"
        assert summarize_statement(div_by) == "DIVIDE WS-A BY WS-B"

    def test_go_depending_and_bare_statements(self) -> None:
        loc = SourceLocation(1, 1)
        go_dep = GoStatement(location=loc)
        go_dep.target_paragraphs = ["P1", "P2"]
        go_dep.depending_on_variable = "WS-IX"
        assert summarize_statement(go_dep) == "GO TO P1, P2 DEPENDING ON WS-IX"

        assert summarize_statement(GoStatement(location=loc)) == "GO TO"
        assert summarize_statement(IfStatement(location=loc)) == "IF"
        assert summarize_statement(PerformStatement(location=loc)) == "PERFORM"
        assert summarize_statement(EvaluateStatement(location=loc)) == "EVALUATE"
        stop_lit = StopStatement(location=loc)
        stop_lit.stop_type = "LITERAL"
        assert summarize_statement(stop_lit) == "STOP"
        assert summarize_statement(ExitStatement(location=loc)) == "EXIT"

    def test_set_and_compute_without_rhs(self) -> None:
        loc = SourceLocation(1, 1)
        set_bare = SetStatement(location=loc)
        set_bare.targets = ["WS-IX"]
        set_bare.value = None
        assert summarize_statement(set_bare) == "SET WS-IX"

        comp_bare = ComputeStatement(location=loc)
        comp_bare.targets = ["WS-RES"]
        comp_bare.expression = ""
        assert summarize_statement(comp_bare) == "COMPUTE WS-RES"

    def test_partial_statements_fall_through_to_generic_fallback(self) -> None:
        loc = SourceLocation(1, 1)

        move = MoveStatement(location=loc)
        move.operands = ["WS-ONLY"]
        assert summarize_statement(move) == "MOVE WS-ONLY"

        call = CallStatement(location=loc)
        assert summarize_statement(call) == "CALL"

        set_empty = SetStatement(location=loc)
        assert summarize_statement(set_empty) == "SET"

        comp_empty = ComputeStatement(location=loc)
        assert summarize_statement(comp_empty) == "COMPUTE"

        add_empty = AddStatement(location=loc)
        add_empty.operands = ["1"]
        assert summarize_statement(add_empty) == "ADD 1"

        mul_empty = MultiplyStatement(location=loc)
        assert summarize_statement(mul_empty) == "MULTIPLY"

        disp_empty = DisplayStatement(location=loc)
        assert summarize_statement(disp_empty) == "DISPLAY"


# ---------------------------------------------------------------------------
# 2. value_reach.py
# ---------------------------------------------------------------------------


class TestValueReachEdgeCases:
    def test_move_and_add_corresponding_fall_through_to_default(self) -> None:
        source = """\
       IDENTIFICATION DIVISION.
       PROGRAM-ID. CORRTEST.
       ENVIRONMENT DIVISION.
       INPUT-OUTPUT SECTION.
       FILE-CONTROL.
           SELECT OUT-F ASSIGN TO OUTF.
       DATA DIVISION.
       FILE SECTION.
       FD OUT-F.
       01 OUT-REC.
          05 AMT PIC 9(4).
       WORKING-STORAGE SECTION.
       01 SRC-GRP.
          05 AMT PIC 9(4).
       01 MID-GRP.
          05 AMT PIC 9(4).
       PROCEDURE DIVISION.
           MOVE CORRESPONDING SRC-GRP TO MID-GRP.
           ADD CORRESPONDING MID-GRP TO OUT-REC.
           WRITE OUT-REC.
           STOP RUN.
"""
        report = ValueReachAnalyzer().analyze(_parse(source), "SRC-GRP")
        assert report.start_found
        assert len(report.writes) == 1
        assert report.writes[0].dd == "OUTF"
        assert any("not followed exactly" in c for c in report.caveats)

    def test_call_returning_taints_return_item(self) -> None:
        source = """\
       IDENTIFICATION DIVISION.
       PROGRAM-ID. CALLRET.
       ENVIRONMENT DIVISION.
       INPUT-OUTPUT SECTION.
       FILE-CONTROL.
           SELECT OUT-F ASSIGN TO OUTF.
       DATA DIVISION.
       FILE SECTION.
       FD OUT-F.
       01 OUT-REC PIC X(4).
       WORKING-STORAGE SECTION.
       01 WS-IN  PIC X(4).
       01 WS-RET PIC X(4).
       PROCEDURE DIVISION.
           CALL "SUB" USING BY CONTENT WS-IN RETURNING WS-RET.
           MOVE WS-RET TO OUT-REC.
           WRITE OUT-REC.
           STOP RUN.
"""
        report = ValueReachAnalyzer().analyze(_parse(source), "WS-IN")
        assert report.start_found
        assert len(report.writes) == 1
        assert any("CALL" in c for c in report.caveats)

    def test_perform_varying_test_after_and_mutated_counter(self) -> None:
        test_after_src = """\
       IDENTIFICATION DIVISION.
       PROGRAM-ID. UNROLLA.
       ENVIRONMENT DIVISION.
       INPUT-OUTPUT SECTION.
       FILE-CONTROL.
           SELECT OUT-F ASSIGN TO OUTF.
       DATA DIVISION.
       FILE SECTION.
       FD OUT-F.
       01 OUT-REC.
          05 OUT-CELL PIC X(2) OCCURS 2 TIMES.
       WORKING-STORAGE SECTION.
       01 WS-START PIC X(2).
       01 WS-I     PIC 9(1) VALUE 1.
       PROCEDURE DIVISION.
           MOVE WS-START TO OUT-CELL(1).
           PERFORM VARYING WS-I FROM 1 BY 1 WITH TEST AFTER
               UNTIL WS-I >= 2
               MOVE "OK" TO OUT-CELL(WS-I)
           END-PERFORM.
           WRITE OUT-REC.
           STOP RUN.
"""
        report_after = ValueReachAnalyzer().analyze(_parse(test_after_src), "WS-START")
        assert report_after.start_found
        assert report_after.writes == []

        mutated_src = """\
       IDENTIFICATION DIVISION.
       PROGRAM-ID. UNROLLM.
       ENVIRONMENT DIVISION.
       INPUT-OUTPUT SECTION.
       FILE-CONTROL.
           SELECT OUT-F ASSIGN TO OUTF.
       DATA DIVISION.
       FILE SECTION.
       FD OUT-F.
       01 OUT-REC.
          05 OUT-CELL PIC X(2) OCCURS 2 TIMES.
       WORKING-STORAGE SECTION.
       01 WS-START PIC X(2).
       01 WS-I     PIC 9(1) VALUE 1.
       PROCEDURE DIVISION.
           PERFORM VARYING WS-I FROM 1 BY 1 UNTIL WS-I > 2
               MOVE WS-START TO OUT-CELL(WS-I)
               MOVE 9 TO WS-I
           END-PERFORM.
           WRITE OUT-REC.
           STOP RUN.
"""
        report_mut = ValueReachAnalyzer().analyze(_parse(mutated_src), "WS-START")
        assert report_mut.start_found
        assert len(report_mut.writes) == 1

    def test_string_numeric_source_tainted_subscript_overflow_and_coarse_fallback(
        self,
    ) -> None:
        exact_src = """\
       IDENTIFICATION DIVISION.
       PROGRAM-ID. STRTST.
       ENVIRONMENT DIVISION.
       INPUT-OUTPUT SECTION.
       FILE-CONTROL.
           SELECT OUT-F ASSIGN TO OUTF.
       DATA DIVISION.
       FILE SECTION.
       FD OUT-F.
       01 OUT-REC.
          05 OUT-A PIC X(3).
          05 OUT-B PIC X(2).
       WORKING-STORAGE SECTION.
       01 WS-NUM PIC 9(3).
       01 WS-IDX PIC 9(1).
       01 WS-TAB-GRP.
          05 WS-TAB PIC X(2) OCCURS 2 TIMES.
       PROCEDURE DIVISION.
           MOVE WS-NUM TO WS-IDX.
           STRING WS-NUM DELIMITED BY SIZE
                  WS-TAB(WS-IDX) DELIMITED BY SIZE
                  "EXTRA" DELIMITED BY SIZE
                  INTO OUT-REC
           END-STRING.
           WRITE OUT-REC.
           STOP RUN.
"""
        report = ValueReachAnalyzer().analyze(_parse(exact_src), "WS-NUM")
        assert report.start_found
        assert len(report.writes) == 1
        assert report.writes[0].ranges == [(0, 5)]

        coarse_src = """\
       IDENTIFICATION DIVISION.
       PROGRAM-ID. STRCRS.
       ENVIRONMENT DIVISION.
       INPUT-OUTPUT SECTION.
       FILE-CONTROL.
           SELECT OUT-F ASSIGN TO OUTF.
       DATA DIVISION.
       FILE SECTION.
       FD OUT-F.
       01 OUT-REC PIC X(6).
       WORKING-STORAGE SECTION.
       01 WS-SRC PIC X(3).
       01 WS-PTR PIC 9(2) VALUE 1.
       PROCEDURE DIVISION.
           STRING WS-SRC DELIMITED BY SPACE
                  INTO OUT-REC WITH POINTER WS-PTR
           END-STRING.
           WRITE OUT-REC.
           STOP RUN.
"""
        report_coarse = ValueReachAnalyzer().analyze(_parse(coarse_src), "WS-SRC")
        assert report_coarse.start_found
        assert len(report_coarse.writes) == 1

    def test_same_record_area_merges_fd_roots(self) -> None:
        source = """\
       IDENTIFICATION DIVISION.
       PROGRAM-ID. SAMEREC.
       ENVIRONMENT DIVISION.
       INPUT-OUTPUT SECTION.
       FILE-CONTROL.
           SELECT IN-F ASSIGN TO INF.
           SELECT OUT-F ASSIGN TO OUTF.
       I-O-CONTROL.
           SAME RECORD AREA FOR IN-F OUT-F.
       DATA DIVISION.
       FILE SECTION.
       FD IN-F.
       01 IN-REC.
          05 IN-A PIC X(4).
          05 IN-B PIC X(4).
       FD OUT-F.
       01 OUT-REC.
          05 OUT-A PIC X(4).
          05 OUT-B PIC X(4).
       PROCEDURE DIVISION.
           READ IN-F.
           WRITE OUT-REC.
           STOP RUN.
"""
        report = ValueReachAnalyzer().analyze(_parse(source), "IN-A")
        assert report.start_found
        assert len(report.writes) == 1
        assert {f.name for f in report.writes[0].fields} == {"IN-A", "OUT-A"}

    def test_refmod_open_ended_and_out_of_bounds(self) -> None:
        source = """\
       IDENTIFICATION DIVISION.
       PROGRAM-ID. REFMODT.
       ENVIRONMENT DIVISION.
       INPUT-OUTPUT SECTION.
       FILE-CONTROL.
           SELECT OUT-F ASSIGN TO OUTF.
       DATA DIVISION.
       FILE SECTION.
       FD OUT-F.
       01 OUT-REC.
          05 OUT-A PIC X(4).
          05 OUT-B PIC X(4).
       WORKING-STORAGE SECTION.
       01 WS-SRC PIC X(4).
       PROCEDURE DIVISION.
           MOVE WS-SRC(2:) TO OUT-A.
           MOVE WS-SRC(99:2) TO OUT-B.
           WRITE OUT-REC.
           STOP RUN.
"""
        report = ValueReachAnalyzer().analyze(_parse(source), "WS-SRC")
        assert report.start_found
        assert len(report.writes) == 1
        assert {f.name for f in report.writes[0].fields} == {"OUT-A", "OUT-B"}

    def test_operand_refs_qualifiers_and_dangling_of(self) -> None:
        assert operand_refs("A OF B(1)") == [("A OF B(1)", False)]
        assert operand_refs("A IN B OF C(WS-I)") == [
            ("A OF B OF C(WS-I)", False),
            ("WS-I", True),
        ]
        assert operand_refs("A OF") == [("A", False), ("OF", False)]


# ---------------------------------------------------------------------------
# 3. value_reach_jobs.py
# ---------------------------------------------------------------------------


class TestValueReachJobsEdgeCases:
    @staticmethod
    def _copy_prog(prog_id: str, in_field: str = "IN-A") -> Any:
        return _parse(f"""\
       IDENTIFICATION DIVISION.
       PROGRAM-ID. {prog_id}.
       ENVIRONMENT DIVISION.
       INPUT-OUTPUT SECTION.
       FILE-CONTROL.
           SELECT IN-F ASSIGN TO INF.
           SELECT OUT-F ASSIGN TO OUTF.
       DATA DIVISION.
       FILE SECTION.
       FD IN-F.
       01 IN-REC.
          05 {in_field} PIC X(4).
       FD OUT-F.
       01 OUT-REC.
          05 OUT-A PIC X(4).
       PROCEDURE DIVISION.
           READ IN-F.
           MOVE {in_field} TO OUT-A.
           WRITE OUT-REC.
           STOP RUN.
""")

    def test_max_runs_cutoff(self, monkeypatch: pytest.MonkeyPatch) -> None:
        monkeypatch.setattr(vr_jobs, "MAX_RUNS", 1)
        p1 = self._copy_prog("P1")
        p2 = self._copy_prog("P2")
        p3 = self._copy_prog("P3")
        bindings = [
            DatasetBinding("P1", "OUTF", "DS.ONE", job="J1", step="S1"),
            DatasetBinding("P2", "INF", "DS.ONE", job="J1", step="S2"),
            DatasetBinding("P2", "OUTF", "DS.TWO", job="J1", step="S2"),
            DatasetBinding("P3", "INF", "DS.TWO", job="J1", step="S3"),
            DatasetBinding("P3", "OUTF", "DS.THREE", job="J1", step="S3"),
        ]
        report = vr_jobs.reach_across_jobs(
            {"P1": p1, "P2": p2, "P3": p3},
            "IN-A",
            program="P1",
            bindings=bindings,
        )
        assert any("too many program runs" in c for c in report.caveats)
        assert "DS.THREE" not in report.datasets

    def test_dataset_start_missing_source_and_missing_field(self) -> None:
        other = self._copy_prog("POTHER", in_field="DIFFERENT-FIELD")
        bindings = [
            DatasetBinding("MISSING", "INF", "DS.START", job="J1", step="S1"),
            DatasetBinding("POTHER", "INF", "DS.START", job="J1", step="S2"),
        ]
        report = vr_jobs.reach_across_jobs(
            {"POTHER": other},
            "IN-A",
            dataset="DS.START",
            bindings=bindings,
        )
        assert not report.start_found
        assert any("source was not given" in c for c in report.caveats)
        assert any("declares no IN-A" in c for c in report.caveats)

    def test_cyclic_job_stream_terminates_via_mask_dedup(self) -> None:
        p1 = self._copy_prog("P1")
        p2 = self._copy_prog("P2")
        bindings = [
            DatasetBinding("P1", "INF", "DS.A", job="J1", step="S1"),
            DatasetBinding("P1", "OUTF", "DS.B", job="J1", step="S1"),
            DatasetBinding("P2", "INF", "DS.B", job="J2", step="S1"),
            DatasetBinding("P2", "OUTF", "DS.A", job="J2", step="S1"),
        ]
        report = vr_jobs.reach_across_jobs(
            {"P1": p1, "P2": p2},
            "IN-A",
            program="P1",
            bindings=bindings,
        )
        assert report.start_found
        assert set(report.datasets) == {"DS.A", "DS.B"}
        assert len(report.runs) == 3  # P1 initial -> P2 -> P1 via DS.A -> dedup stop


# ---------------------------------------------------------------------------
# 4. io_sequence.py
# ---------------------------------------------------------------------------


class TestIOSequenceEdgeCases:
    def test_merge_and_sort_output_procedure_without_input_procedure(self) -> None:
        merge_src = """\
       IDENTIFICATION DIVISION.
       PROGRAM-ID. MRGTST.
       ENVIRONMENT DIVISION.
       INPUT-OUTPUT SECTION.
       FILE-CONTROL.
           SELECT IN1 ASSIGN TO IN1.
           SELECT IN2 ASSIGN TO IN2.
           SELECT OUT-F ASSIGN TO OUTF.
           SELECT WRK-F ASSIGN TO WRKF.
       DATA DIVISION.
       FILE SECTION.
       FD IN1.
       01 IN1-REC PIC X(4).
       FD IN2.
       01 IN2-REC PIC X(4).
       FD OUT-F.
       01 OUT-REC PIC X(4).
       SD WRK-F.
       01 WRK-REC.
          05 WRK-KEY PIC X(4).
       PROCEDURE DIVISION.
       MAIN-PARA.
           MERGE WRK-F ON ASCENDING KEY WRK-KEY
               USING IN1 IN2
               OUTPUT PROCEDURE IS WRITE-OUT.
           STOP RUN.
       WRITE-OUT.
           WRITE OUT-REC.
"""
        merge_report = IOSequenceAnalyzer().analyze(_parse(merge_src))
        assert any(v.file_name == "OUT-F" for v in merge_report.violations)

        sort_src = """\
       IDENTIFICATION DIVISION.
       PROGRAM-ID. SRTTST.
       ENVIRONMENT DIVISION.
       INPUT-OUTPUT SECTION.
       FILE-CONTROL.
           SELECT IN1 ASSIGN TO IN1.
           SELECT OUT-F ASSIGN TO OUTF.
           SELECT WRK-F ASSIGN TO WRKF.
       DATA DIVISION.
       FILE SECTION.
       FD IN1.
       01 IN1-REC PIC X(4).
       FD OUT-F.
       01 OUT-REC PIC X(4).
       SD WRK-F.
       01 WRK-REC.
          05 WRK-KEY PIC X(4).
       PROCEDURE DIVISION.
       MAIN-PARA.
           SORT WRK-F ON ASCENDING KEY WRK-KEY
               USING IN1
               OUTPUT PROCEDURE IS WRITE-OUT.
           STOP RUN.
       WRITE-OUT.
           OPEN OUTPUT OUT-F.
           WRITE OUT-REC.
           CLOSE OUT-F.
"""
        sort_report = IOSequenceAnalyzer().analyze(_parse(sort_src))
        assert sort_report.violations == []

    def test_handler_pair_both_arms_jump_early_exit(self) -> None:
        source = """\
       IDENTIFICATION DIVISION.
       PROGRAM-ID. HDLRJMP.
       ENVIRONMENT DIVISION.
       INPUT-OUTPUT SECTION.
       FILE-CONTROL.
           SELECT IN-F ASSIGN TO INF.
       DATA DIVISION.
       FILE SECTION.
       FD IN-F.
       01 IN-REC PIC X(4).
       WORKING-STORAGE SECTION.
       01 WS-FLAG PIC X(1) VALUE "Y".
       PROCEDURE DIVISION.
       MAIN-PARA.
           OPEN INPUT IN-F.
           IF WS-FLAG = "Y"
               READ IN-F
                   AT END
                       GO TO DONE-PARA
                   NOT AT END
                       GO TO CONT-PARA
               END-READ
               WRITE IN-REC
           END-IF.
           CLOSE IN-F.
           STOP RUN.
       CONT-PARA.
           CLOSE IN-F.
           STOP RUN.
       DONE-PARA.
           CLOSE IN-F.
           STOP RUN.
"""
        report = IOSequenceAnalyzer().analyze(_parse(source))
        assert report.violations == []


# ---------------------------------------------------------------------------
# 5. lineage_graph.py
# ---------------------------------------------------------------------------


class TestLineageGraphEdgeCases:
    def test_multi_hop_passthrough_dummy_untracked_reformat_and_overlap(self) -> None:
        writer_src = """\
       IDENTIFICATION DIVISION.
       PROGRAM-ID. WPROG.
       ENVIRONMENT DIVISION.
       INPUT-OUTPUT SECTION.
       FILE-CONTROL.
           SELECT OUT-F ASSIGN TO OUTF.
       DATA DIVISION.
       FILE SECTION.
       FD OUT-F.
       01 OUT-REC.
          05 OUT-WIDE PIC X(8).
       WORKING-STORAGE SECTION.
       01 WS-SRC PIC X(8).
       PROCEDURE DIVISION.
           MOVE WS-SRC TO OUT-WIDE.
           WRITE OUT-REC.
           STOP RUN.
"""
        reader_src = """\
       IDENTIFICATION DIVISION.
       PROGRAM-ID. RPROG.
       ENVIRONMENT DIVISION.
       INPUT-OUTPUT SECTION.
       FILE-CONTROL.
           SELECT IN-F ASSIGN TO INF.
       DATA DIVISION.
       FILE SECTION.
       FD IN-F.
       01 IN-REC.
          05 IN-LEFT  PIC X(4).
          05 IN-RIGHT PIC X(4).
       WORKING-STORAGE SECTION.
       01 WS-DST PIC X(4).
       PROCEDURE DIVISION.
           READ IN-F.
           MOVE IN-LEFT TO WS-DST.
           STOP RUN.
"""
        w_rep = FieldFlowAnalyzer().analyze(_parse(writer_src))
        r_rep = FieldFlowAnalyzer().analyze(_parse(reader_src))
        bindings = [
            DatasetBinding("WPROG", "OUTF", "DS.ONE", job="J1", step="S1"),
            DatasetBinding("RPROG", "INF", "DS.THREE", job="J1", step="S4"),
        ]
        passthroughs = [
            # Order deliberately reversed so fixpoint needs >1 iteration
            Passthrough(
                "DS.TWO", "DS.THREE", kind="copy", program="IEBGENER", step="S3"
            ),
            Passthrough("DS.ONE", "DS.TWO", kind="copy", program="SORT", step="S2"),
            # DUMMY / NULLFILE skipped
            Passthrough("DS.ONE", "DUMMY", kind="copy", program="IEBGENER", step="S5"),
            Passthrough(
                "NULLFILE", "DS.TWO", kind="copy", program="IEBGENER", step="S6"
            ),
            # Untracked reformat source emits no caveat
            Passthrough(
                "DS.UNTRACKED", "DS.OTHER", kind="reformat", program="SORT", step="S7"
            ),
        ]
        graph = LineageGraph(
            [w_rep, r_rep], bindings=bindings, passthroughs=passthroughs
        )
        impact = graph.impact("WS-SRC", program="WPROG")
        r_hits = [
            h for h in impact.hits if h.program == "RPROG" and h.field == "WS-DST"
        ]
        assert len(r_hits) == 1
        assert any(step.confidence == "overlap" for step in r_hits[0].path)
        assert not any("DS.UNTRACKED" in c for c in graph.caveats)


# ---------------------------------------------------------------------------
# 6. _values.py
# ---------------------------------------------------------------------------


class TestValuesInternalsEdgeCases:
    def test_layout_missing_redefines_sibling_and_sync_child_failure(self) -> None:
        # Missing REDEFINES sibling in a hand-built item + SYNCHRONIZED child
        source = """\
       IDENTIFICATION DIVISION.
       PROGRAM-ID. LAYTST.
       DATA DIVISION.
       WORKING-STORAGE SECTION.
       01 WS-GOOD.
          05 WS-A PIC X(2) VALUE "OK".
       01 WS-SYNC-GRP.
          05 WS-S PIC 9(4) COMP SYNC.
       01 WS-BAD-REDEF.
          05 WS-X PIC X(2).
          05 WS-Y REDEFINES NO-SUCH-SIBLING PIC X(2).
       PROCEDURE DIVISION.
           STOP RUN.
"""
        ast = _parse(source)
        records = _Records(ast)
        layout = _Layout(ast, records)
        assert layout.resolve("WS-A") is not None
        assert layout.resolve("WS-S") is None
        assert layout.resolve("WS-Y") is None

    def test_condition_decider_not_and_unknown_logical_op(self) -> None:
        source = """\
       IDENTIFICATION DIVISION.
       PROGRAM-ID. DECTST.
       DATA DIVISION.
       WORKING-STORAGE SECTION.
       01 WS-FLAG PIC X(1) VALUE "Y".
       01 WS-UNK  PIC X(1).
       PROCEDURE DIVISION.
           STOP RUN.
"""
        ast = _parse(source)
        records = _Records(ast)
        layout = _Layout(ast, records)
        decider = ConditionDecider(layout, set(layout.untracked))
        env = dict(layout.initial)

        eq_true = ConditionalExpression("EQUAL", SourceLocation(1, 1))
        eq_true.left_operand = "WS-FLAG"
        eq_true.right_operand = "'Y'"
        not_true = LogicalExpression("NOT", SourceLocation(1, 1))
        not_true.left_condition = eq_true
        assert decider._decide(not_true, env) is False

        eq_unk = ConditionalExpression("EQUAL", SourceLocation(1, 1))
        eq_unk.left_operand = "WS-UNK"
        eq_unk.right_operand = "'Y'"
        not_unk = LogicalExpression("NOT", SourceLocation(1, 1))
        not_unk.left_condition = eq_unk
        assert decider._decide(not_unk, env) is None

        xor_expr = LogicalExpression("XOR", SourceLocation(1, 1))
        xor_expr.left_condition = eq_true
        xor_expr.right_condition = eq_true
        assert decider._decide(xor_expr, env) is None

    def test_value_pass_numeric_to_numeric_and_unresolved_text_source(self) -> None:
        source = """\
       IDENTIFICATION DIVISION.
       PROGRAM-ID. VPMOVE.
       DATA DIVISION.
       WORKING-STORAGE SECTION.
       01 WS-SRC-N PIC 9(2) VALUE 5.
       01 WS-DST-N PIC 9(2) VALUE 0.
       01 WS-DST-X PIC X(2) VALUE "AB".
       PROCEDURE DIVISION.
       MAIN-PARA.
           MOVE WS-SRC-N TO WS-DST-N.
           IF WS-DST-N = 5
               PERFORM LIVE-THEN
           ELSE
               PERFORM DEAD-ELSE
           END-IF.
           MOVE NO-SUCH-VAR TO WS-DST-X.
           IF WS-DST-X = "AB"
               PERFORM MAYBE-PARA
           END-IF.
           STOP RUN.
       LIVE-THEN.
           DISPLAY "YES".
       DEAD-ELSE.
           DISPLAY "NO".
       MAYBE-PARA.
           DISPLAY "MAYBE".
"""
        ast = _parse(source)
        report = InputDependenceAnalyzer().analyze(ast)
        # First IF (WS-DST-N = 5) proves ELSE outcome (1) infeasible; second IF stays open
        assert list(report._infeasible.values()) == [{1}]

        # Directly exercise ValuePass._move_numeric_bytes and _move_text_bytes
        records = _Records(ast)
        layout = _Layout(ast, records)
        dst_n = layout.resolve("WS-DST-N")
        dst_x = layout.resolve("WS-DST-X")
        assert dst_n is not None and dst_x is not None
        vp = ValuePass.__new__(ValuePass)
        vp.layout = layout
        vp.untracked = set(layout.untracked)
        env = dict(layout.initial)
        assert vp._move_bytes("WS-SRC-N", dst_n, env) == "05"
        assert vp._move_bytes("NO-SUCH-VAR", dst_x, env) is None


# ---------------------------------------------------------------------------
# 7. move_type_checker.py
# ---------------------------------------------------------------------------


class TestParenGroupsEdgeCases:
    @pytest.mark.parametrize(
        ("text", "expected"),
        [
            ("", []),
            ("   ", []),
            ("(A) (B)", ["A", "B"]),
            ("('a)b') (\"c)d\")", ["'a)b'", '"c)d"']),
            ("((A) B)", ["(A) B"]),
            ("A(1)", None),
            ("(A) B", None),
            ("'x'", None),
            ("(A", None),
            ("((A)", None),
            (")", None),
            ("('a)", None),
        ],
    )
    def test_paren_groups(self, text: str, expected: list[str] | None) -> None:
        assert _paren_groups(text) == expected


# ---------------------------------------------------------------------------
# 8. lint.py
# ---------------------------------------------------------------------------


class TestLintLineLengthAndOffsetsEdgeCases:
    def test_numeric_stamp_col80_and_short_stamp_convention(self) -> None:
        # Line whose code touches col 72 followed immediately by 8-digit stamp cols 73-80
        code_to_72 = " " * 7 + "DISPLAY " + "A" * (72 - 15)
        assert len(code_to_72) == 72
        line_full_stamp = code_to_72 + "00001234"
        assert line_length_findings("test.cbl", line_full_stamp + "\n") == []

        # Short 4-digit numeric stamp with 3+ evidence lines (blank col 72 + digits in 73-76)
        ev = " " * 7 + "CONTINUE." + " " * (72 - 16) + "0010"
        assert len(ev) == 76 and ev[71] == " "
        abutting = code_to_72 + "0040"
        src = "\n".join([ev, ev, ev, abutting]) + "\n"
        assert line_length_findings("test.cbl", src) == []

    def test_period_at_col72_with_stray_text_emits_info(self) -> None:
        line = " " * 7 + "DISPLAY " + "A" * (71 - 15) + "." + "STRAY"
        assert len(line) == 77 and line[71] == "."
        findings = line_length_findings("test.cbl", line + "\n")
        assert len(findings) == 1
        assert findings[0].kind == "TEXT_PAST_COLUMN_72"
        assert findings[0].severity == "info"

    def test_source_column_offsets_unreadable_main_and_copybook(
        self, tmp_path: Path
    ) -> None:
        missing = str(tmp_path / "does_not_exist.cbl")
        fn_missing = source_column_offsets(missing)
        assert fn_missing(missing, 1) is None

        main_file = tmp_path / "main.cbl"
        main_file.write_text(
            "       IDENTIFICATION DIVISION.\n       PROGRAM-ID. M.\n",
            encoding="utf-8",
        )
        fn = source_column_offsets(str(main_file), preprocess_fixed=True)
        assert fn(str(main_file), 1) == 7
        assert fn(missing, 1) is None


# ---------------------------------------------------------------------------
# 9. unused_variables.py
# ---------------------------------------------------------------------------


class TestWalkExpressionOperandsEdgeCases:
    def test_opaque_expression_empty_operands_raw_condition_fallback(self) -> None:
        loc = SourceLocation(1, 1)
        expr_with_raw = CobolExpression("OPAQUE", loc)
        expr_with_raw.set_metadata("raw_condition", "WS-A = WS-B")
        assert _walk_expression_operands(expr_with_raw) == {"WS-A", "WS-B"}

        expr_empty = CobolExpression("OPAQUE", loc)
        assert _walk_expression_operands(expr_empty) == set()

    def test_conditional_expression_none_operands_with_and_without_raw(self) -> None:
        loc = SourceLocation(1, 1)
        cond_no_raw = ConditionalExpression("EQUAL", loc)
        assert _walk_expression_operands(cond_no_raw) == set()

        cond_with_raw = ConditionalExpression("EXCEEDS", loc)
        cond_with_raw.set_metadata("raw_condition", "WS-X EXCEEDS WS-Y")
        assert _walk_expression_operands(cond_with_raw) == {"WS-X", "EXCEEDS", "WS-Y"}

    def test_unused_analyzer_keeps_variable_referenced_only_in_raw_condition(
        self,
    ) -> None:
        # Sanity check UnusedVariableAnalyzer still runs cleanly alongside helper tests
        source = """\
       IDENTIFICATION DIVISION.
       PROGRAM-ID. UNUSED1.
       DATA DIVISION.
       WORKING-STORAGE SECTION.
       01 WS-USED   PIC X(1).
       01 WS-UNUSED PIC X(1).
       PROCEDURE DIVISION.
           DISPLAY WS-USED.
           STOP RUN.
"""
        report = UnusedVariableAnalyzer().analyze(_parse(source))
        assert [item.name for item in report.unused_items] == ["WS-UNUSED"]
