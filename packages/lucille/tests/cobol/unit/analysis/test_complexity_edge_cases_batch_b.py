"""Edge-case unit tests covering branches in refactored cobol/analysis modules.

Covers batch B review gaps:
- invocation_counts.py: _body_has_early_exit, is_plain_eof_loop, _eval_logical
- field_lineage.py: _visit_release, _visit_return, _bfs_port_flows / _summarize
- constraints.py: _extract_evaluate_group, _build_register_relational,
  _Carriers.call_return_code / sql_code
- input_dependence.py: _Builder._stmt_goto, _push_token_children
- field_widening.py: _layout_redefines (widened record REDEFINES another)
"""

from __future__ import annotations

from lucille.cobol.analysis.boundary_inventory import BoundaryInventoryAnalyzer
from lucille.cobol.analysis.constraints import ConstraintExtractor
from lucille.cobol.analysis.field_lineage import FieldFlowAnalyzer
from lucille.cobol.analysis.field_widening import FieldWideningAnalyzer
from lucille.cobol.analysis.input_dependence import (
    REASON_DEAD,
    InputDependenceAnalyzer,
    _statement_tokens,
)
from lucille.cobol.analysis.invocation_counts import (
    count_invocations,
    is_plain_eof_loop,
)
from lucille.cobol.analysis.lineage_graph import LineageGraph
from lucille.cobol.layout.program import ProgramLayoutIndex
from lucille.cobol.models.ast_base import SourceLocation
from lucille.cobol.models.statements.control import PerformStatement
from lucille.cobol.models.statements.data import DisplayStatement
from tests.cobol._builders import FAIL_FAST, parse, program

# ---------------------------------------------------------------------------
# Gap 2: invocation_counts.py
# ---------------------------------------------------------------------------

_INVOCATION_HEADER = """\
       IDENTIFICATION DIVISION.
       PROGRAM-ID. COUNTSB.
       ENVIRONMENT DIVISION.
       INPUT-OUTPUT SECTION.
       FILE-CONTROL.
           SELECT IN-FILE ASSIGN TO 'IN.DAT'
               ORGANIZATION IS INDEXED
               ACCESS MODE IS RANDOM
               RECORD KEY IS IN-KEY
               FILE STATUS IS WS-FS.
           SELECT WORK-FILE ASSIGN TO 'WORK.DAT'.
       DATA DIVISION.
       FILE SECTION.
       FD  IN-FILE.
       01  IN-REC.
           05  IN-KEY          PIC X(5).
       SD  WORK-FILE.
       01  WORK-REC.
           05  WORK-KEY        PIC X(5).
       WORKING-STORAGE SECTION.
       01  WS-FS               PIC XX.
       01  WS-EOF              PIC X VALUE 'N'.
       01  WS-IN               PIC X.
       01  WS-N                PIC 9 VALUE 0.
       PROCEDURE DIVISION.
"""


def _parse_invocation_program(procedure: str):
    result = parse(
        _INVOCATION_HEADER + procedure, recovery=FAIL_FAST, filename="countsb.cbl"
    )
    assert result.ast is not None, result.errors
    return result.ast


def _boundary_counts(procedure: str) -> dict[str, list[int | None]]:
    ast = _parse_invocation_program(procedure)
    index = ProgramLayoutIndex.build(ast)
    report = BoundaryInventoryAnalyzer().analyze(ast, index)
    counts = count_invocations(ast, report, index)
    found: dict[str, list[int | None]] = {}
    for boundary in report.boundaries:
        ref = boundary.ref
        found.setdefault(f"{ref.category}:{ref.key}", []).append(
            counts.for_boundary(ref)
        )
    return found


def _first_until_perform(ast) -> PerformStatement:
    performs = [
        node
        for node in ast.traverse_depth_first()
        if isinstance(node, PerformStatement) and node.perform_type == "UNTIL"
    ]
    assert performs
    return performs[0]


class TestInvocationCountsEdgeCases:
    def test_is_plain_eof_loop_clean_out_of_line_perform(self) -> None:
        ast = _parse_invocation_program("""\
       MAIN-PARA.
           PERFORM UNTIL WS-EOF = 'Y'
               PERFORM PROCESS-REC
           END-PERFORM
           STOP RUN.
       PROCESS-REC.
           ADD 1 TO WS-N.
""")
        index = ProgramLayoutIndex.build(ast)
        assert is_plain_eof_loop(ast, _first_until_perform(ast), index) is True

    def test_is_plain_eof_loop_clean_cyclic_perform(self) -> None:
        ast = _parse_invocation_program("""\
       MAIN-PARA.
           PERFORM UNTIL WS-EOF = 'Y'
               PERFORM STEP-A
           END-PERFORM
           STOP RUN.
       STEP-A.
           PERFORM STEP-B.
       STEP-B.
           PERFORM STEP-A.
""")
        index = ProgramLayoutIndex.build(ast)
        assert is_plain_eof_loop(ast, _first_until_perform(ast), index) is True

    def test_is_plain_eof_loop_false_on_unknown_perform_target(self) -> None:
        ast = _parse_invocation_program("""\
       MAIN-PARA.
           PERFORM UNTIL WS-EOF = 'Y'
               PERFORM NO-SUCH-PARA
           END-PERFORM
           STOP RUN.
""")
        index = ProgramLayoutIndex.build(ast)
        assert is_plain_eof_loop(ast, _first_until_perform(ast), index) is False

    def test_is_plain_eof_loop_sort_procedures_clean_and_early_exit(self) -> None:
        clean_ast = _parse_invocation_program("""\
       MAIN-PARA.
           PERFORM UNTIL WS-EOF = 'Y'
               SORT WORK-FILE ON ASCENDING KEY WORK-KEY
                   INPUT PROCEDURE IS SORT-IN
                   OUTPUT PROCEDURE IS SORT-OUT
           END-PERFORM
           STOP RUN.
       SORT-IN.
           ADD 1 TO WS-N.
       SORT-OUT.
           ADD 1 TO WS-N.
""")
        assert (
            is_plain_eof_loop(
                clean_ast,
                _first_until_perform(clean_ast),
                ProgramLayoutIndex.build(clean_ast),
            )
            is True
        )

        missing_ast = _parse_invocation_program("""\
       MAIN-PARA.
           PERFORM UNTIL WS-EOF = 'Y'
               SORT WORK-FILE ON ASCENDING KEY WORK-KEY
                   INPUT PROCEDURE IS SORT-IN
                   OUTPUT PROCEDURE IS MISSING-OUT
           END-PERFORM
           STOP RUN.
       SORT-IN.
           ADD 1 TO WS-N.
""")
        assert (
            is_plain_eof_loop(
                missing_ast,
                _first_until_perform(missing_ast),
                ProgramLayoutIndex.build(missing_ast),
            )
            is False
        )

        jump_ast = _parse_invocation_program("""\
       MAIN-PARA.
           PERFORM UNTIL WS-EOF = 'Y'
               SORT WORK-FILE ON ASCENDING KEY WORK-KEY
                   INPUT PROCEDURE IS SORT-IN
                   OUTPUT PROCEDURE IS SORT-OUT
           END-PERFORM
           STOP RUN.
       SORT-IN.
           GO TO ABORT-PARA.
       SORT-OUT.
           ADD 1 TO WS-N.
       ABORT-PARA.
           STOP RUN.
""")
        assert (
            is_plain_eof_loop(
                jump_ast,
                _first_until_perform(jump_ast),
                ProgramLayoutIndex.build(jump_ast),
            )
            is False
        )

    def test_is_plain_eof_loop_false_on_compound_until_fields(self) -> None:
        ast = _parse_invocation_program("""\
       MAIN-PARA.
           PERFORM UNTIL WS-EOF = 'Y' OR WS-N >= 3
               ADD 1 TO WS-N
           END-PERFORM
           STOP RUN.
""")
        index = ProgramLayoutIndex.build(ast)
        assert is_plain_eof_loop(ast, _first_until_perform(ast), index) is False

    def test_eval_logical_and_both_true_and_one_false(self) -> None:
        both_true = _boundary_counts("""\
       MAIN-PARA.
           OPEN INPUT IN-FILE
           IF WS-FS = '00' AND WS-FS NOT = '10'
               CONTINUE
           ELSE
               STOP RUN
           END-IF
           ACCEPT WS-IN
           STOP RUN.
""")
        assert both_true["OPEN:IN-FILE"] == [1]
        assert both_true["ACCEPT:WS-IN"] == [1]

        one_false = _boundary_counts("""\
       MAIN-PARA.
           OPEN INPUT IN-FILE
           IF WS-FS = '00' AND WS-FS = '10'
               STOP RUN
           END-IF
           ACCEPT WS-IN
           STOP RUN.
""")
        assert one_false["OPEN:IN-FILE"] == [1]
        assert one_false["ACCEPT:WS-IN"] == [1]

    def test_eval_logical_or_both_false_and_one_true(self) -> None:
        both_false = _boundary_counts("""\
       MAIN-PARA.
           OPEN INPUT IN-FILE
           IF WS-FS = '10' OR WS-FS = '23'
               STOP RUN
           END-IF
           ACCEPT WS-IN
           STOP RUN.
""")
        assert both_false["OPEN:IN-FILE"] == [1]
        assert both_false["ACCEPT:WS-IN"] == [1]

        one_true = _boundary_counts("""\
       MAIN-PARA.
           OPEN INPUT IN-FILE
           IF WS-FS = '00' OR WS-FS = '23'
               CONTINUE
           ELSE
               STOP RUN
           END-IF
           ACCEPT WS-IN
           STOP RUN.
""")
        assert one_true["OPEN:IN-FILE"] == [1]
        assert one_true["ACCEPT:WS-IN"] == [1]


# ---------------------------------------------------------------------------
# Gap 4: field_lineage.py
# ---------------------------------------------------------------------------


class TestFieldLineageEdgeCases:
    def test_sort_release_from_and_return_into_emit_overlay_edges(self) -> None:
        source = program(
            program_id="SORTLIN",
            environment=(
                "       INPUT-OUTPUT SECTION.\n"
                "       FILE-CONTROL.\n"
                "           SELECT SORT-FILE ASSIGN TO 'SORTWK'.\n"
            ),
            file_section=(
                "       SD  SORT-FILE.\n"
                "       01  SORT-REC.\n"
                "           05  SD-KEY          PIC X(5).\n"
                "           05  SD-AMT          PIC 9(5).\n"
            ),
            working_storage=(
                "       01  WS-IN-REC.\n"
                "           05  WS-IN-KEY       PIC X(5).\n"
                "           05  WS-IN-AMT       PIC 9(5).\n"
                "       01  WS-OUT-REC.\n"
                "           05  WS-OUT-KEY      PIC X(5).\n"
                "           05  WS-OUT-AMT      PIC 9(5).\n"
                "       01  WS-EOF              PIC X VALUE 'N'.\n"
            ),
            procedure=(
                "       MAIN-PARA.\n"
                "           SORT SORT-FILE ON ASCENDING KEY SD-KEY\n"
                "               INPUT PROCEDURE IS IN-PROC\n"
                "               OUTPUT PROCEDURE IS OUT-PROC\n"
                "           STOP RUN.\n"
                "       IN-PROC.\n"
                "           RELEASE SORT-REC FROM WS-IN-REC.\n"
                "       OUT-PROC.\n"
                "           RETURN SORT-FILE INTO WS-OUT-REC\n"
                "               AT END MOVE 'Y' TO WS-EOF\n"
                "           END-RETURN.\n"
            ),
        )
        result = parse(source, recovery=FAIL_FAST, filename="sortlin.cbl")
        assert result.ast is not None, result.errors
        report = FieldFlowAnalyzer().analyze(result.ast)

        release_edges = {
            (e.source.label(), e.target.label())
            for e in report.edges
            if e.statement == "RELEASE FROM"
        }
        return_edges = {
            (e.source.label(), e.target.label())
            for e in report.edges
            if e.statement == "RETURN INTO"
        }
        assert ("WS-IN-REC.WS-IN-KEY", "SORT-REC.SD-KEY") in release_edges
        assert ("WS-IN-REC.WS-IN-AMT", "SORT-REC.SD-AMT") in release_edges
        assert ("SORT-REC.SD-KEY", "WS-OUT-REC.WS-OUT-KEY") in return_edges
        assert ("SORT-REC.SD-AMT", "WS-OUT-REC.WS-OUT-AMT") in return_edges

    def test_summarize_truncates_at_limit_and_stops_outer_loop(self) -> None:
        source = program(
            program_id="SUMLIM",
            environment=(
                "       INPUT-OUTPUT SECTION.\n"
                "       FILE-CONTROL.\n"
                "           SELECT IN-FILE ASSIGN TO 'INDD'.\n"
                "           SELECT OUT-FILE ASSIGN TO 'OUTDD'.\n"
            ),
            file_section=(
                "       FD  IN-FILE.\n"
                "       01  IN-REC.\n"
                "           05  IN-A            PIC X(4).\n"
                "           05  IN-B            PIC X(4).\n"
                "       FD  OUT-FILE.\n"
                "       01  OUT-REC.\n"
                "           05  OUT-A           PIC X(4).\n"
                "           05  OUT-B           PIC X(4).\n"
            ),
            procedure=(
                "       MAIN-PARA.\n"
                "           READ IN-FILE\n"
                "           MOVE IN-A TO OUT-A\n"
                "           MOVE IN-B TO OUT-B\n"
                "           WRITE OUT-REC\n"
                "           STOP RUN.\n"
            ),
        )
        result = parse(source, recovery=FAIL_FAST, filename="sumlim.cbl")
        assert result.ast is not None, result.errors

        full = FieldFlowAnalyzer().analyze(result.ast)
        assert len(full.summary) == 2
        assert full.summary_truncated is False

        limited = FieldFlowAnalyzer(summary_limit=1).analyze(result.ast)
        assert limited.summary_truncated is True
        assert len(limited.summary) == 1
        assert any("summary_limit" in caveat for caveat in limited.caveats)

        flows, truncated = FieldFlowAnalyzer._summarize(full.edges, limit=1)
        assert truncated is True
        assert len(flows) == 1

        zero_flows, zero_truncated = FieldFlowAnalyzer._summarize(full.edges, limit=0)
        assert zero_truncated is True
        assert zero_flows == []


# ---------------------------------------------------------------------------
# Gap 6: constraints.py
# ---------------------------------------------------------------------------

_CONSTRAINTS_HEADER = """\
       IDENTIFICATION DIVISION.
       PROGRAM-ID. CONEDGE.
       ENVIRONMENT DIVISION.
       INPUT-OUTPUT SECTION.
       FILE-CONTROL.
           SELECT F1 ASSIGN TO 'F1.DAT'.
       DATA DIVISION.
       FILE SECTION.
       FD  F1.
       01  F1-REC.
           05  F1-QTY          PIC 9(3).
           05  F1-STATUS       PIC X.
              88  F1-VALID     VALUE 'A' 'B'.
       WORKING-STORAGE SECTION.
       01  WS-EOF              PIC X VALUE 'N'.
       01  WS-INTERNAL         PIC X VALUE 'Z'.
       01  WS-EXPECTED         PIC S9(4) COMP VALUE 0.
       01  WS-SQL-EXPECTED     PIC S9(9) COMP VALUE 0.
       01  SQLCA.
           05  SQLCODE         PIC S9(9) COMP.
       PROCEDURE DIVISION.
       MAIN-PARA.
           READ F1
               AT END MOVE 'Y' TO WS-EOF
           END-READ
"""


def _extract_constraints(procedure_body: str):
    result = parse(
        _CONSTRAINTS_HEADER + procedure_body,
        recovery=FAIL_FAST,
        filename="conedge.cbl",
    )
    assert result.ast is not None, result.errors
    assert result.errors == []
    index = ProgramLayoutIndex.build(result.ast)
    boundary_report = BoundaryInventoryAnalyzer().analyze(result.ast, index)
    return ConstraintExtractor().extract(result.ast, index, boundary_report)


class TestConstraintsEdgeCases:
    def test_evaluate_true_partially_unsupported_compound_when_fails_group(
        self,
    ) -> None:
        report = _extract_constraints(
            "           EVALUATE TRUE\n"
            "               WHEN F1-VALID AND WS-INTERNAL = 'X'\n"
            "                   DISPLAY 'HIT'\n"
            "               WHEN OTHER\n"
            "                   DISPLAY 'OTHER'\n"
            "           END-EVALUATE\n"
            "           STOP RUN.\n"
        )
        assert len(report.branches) == 1
        branch = report.branches[0]
        assert "WHEN_1" not in branch.arms
        assert "WHEN_OTHER" not in branch.arms
        assert any("WS-INTERNAL" in note for note in branch.unsupported)
        assert any("prior WHEN arm" in note for note in branch.unsupported)

    def test_return_code_compared_with_non_literal_is_unsupported(self) -> None:
        report = _extract_constraints(
            "           CALL 'SUBPGM' USING F1-REC\n"
            "           IF RETURN-CODE = WS-EXPECTED\n"
            "               DISPLAY 'OK'\n"
            "           END-IF\n"
            "           STOP RUN.\n"
        )
        assert any(
            "RETURN-CODE compared with a non-literal operand" in note
            for note in report.unsupported
        )

    def test_sqlcode_compared_with_non_literal_is_unsupported(self) -> None:
        report = _extract_constraints(
            "           EXEC SQL SELECT QTY INTO :F1-QTY FROM ORDERS END-EXEC\n"
            "           IF SQLCODE = WS-SQL-EXPECTED\n"
            "               DISPLAY 'OK'\n"
            "           END-IF\n"
            "           STOP RUN.\n"
        )
        assert any(
            "SQLCODE compared with a non-literal operand" in note
            for note in report.unsupported
        )

    def test_call_in_other_branch_arm_is_not_credited_for_return_code(self) -> None:
        report = _extract_constraints(
            "           IF F1-QTY > 10\n"
            "               CALL 'SUBPGM' USING F1-REC\n"
            "           END-IF\n"
            "           IF RETURN-CODE = 0\n"
            "               DISPLAY 'OK'\n"
            "           END-IF\n"
            "           STOP RUN.\n"
        )
        assert any(
            "RETURN-CODE is read with no CALL before it" in note
            for note in report.unsupported
        )

    def test_intervening_write_to_return_code_clobbers_call(self) -> None:
        report = _extract_constraints(
            "           CALL 'SUBPGM' USING F1-REC\n"
            "           MOVE 0 TO RETURN-CODE\n"
            "           IF RETURN-CODE = 0\n"
            "               DISPLAY 'OK'\n"
            "           END-IF\n"
            "           STOP RUN.\n"
        )
        assert any(
            "RETURN-CODE is read with no CALL before it" in note
            for note in report.unsupported
        )

    def test_exec_sql_in_other_branch_arm_is_not_credited_for_sqlcode(self) -> None:
        report = _extract_constraints(
            "           IF F1-QTY > 10\n"
            "               EXEC SQL SELECT QTY INTO :F1-QTY FROM ORDERS END-EXEC\n"
            "           END-IF\n"
            "           IF SQLCODE = 0\n"
            "               DISPLAY 'OK'\n"
            "           END-IF\n"
            "           STOP RUN.\n"
        )
        assert any(
            "SQLCODE is read with no SQL statement before it" in note
            for note in report.unsupported
        )

    def test_intervening_call_clobbers_sqlcode(self) -> None:
        report = _extract_constraints(
            "           EXEC SQL SELECT QTY INTO :F1-QTY FROM ORDERS END-EXEC\n"
            "           CALL 'SUBPGM' USING F1-REC\n"
            "           IF SQLCODE = 0\n"
            "               DISPLAY 'OK'\n"
            "           END-IF\n"
            "           STOP RUN.\n"
        )
        assert any(
            "SQLCODE is read with no SQL statement before it" in note
            for note in report.unsupported
        )


# ---------------------------------------------------------------------------
# Gap 9: input_dependence.py
# ---------------------------------------------------------------------------


def _line_of(source: str, needle: str) -> int:
    for lineno, line in enumerate(source.split("\n"), start=1):
        if needle in line:
            return lineno
    raise AssertionError(needle)


class TestInputDependenceEdgeCases:
    def test_goto_unknown_paragraph_terminates_statically(self) -> None:
        source = program(
            program_id="BADGOTO",
            working_storage="       01  WS-A PIC 9 VALUE 0.\n",
            procedure=(
                "       MAIN-PARA.\n"
                "           GO TO UNKNOWN-PARA.\n"
                "       AFTER-PARA.\n"
                "           DISPLAY 'AFTER-GOTO'\n"
                "           STOP RUN.\n"
            ),
        )
        result = parse(source, recovery=FAIL_FAST, filename="badgoto.cbl")
        assert result.ast is not None, result.errors
        report = InputDependenceAnalyzer().analyze(result.ast)
        assert report.incomplete is None
        unreachable = report.unreachable({})
        after_line = _line_of(source, "DISPLAY 'AFTER-GOTO'")
        assert unreachable.paragraphs.get("AFTER-PARA") == REASON_DEAD
        assert unreachable.statements.get(after_line) == REASON_DEAD

    def test_independent_if_with_input_fed_body_stays_independent(self) -> None:
        source = program(
            program_id="BODYISO",
            working_storage=(
                "       01  WS-A PIC 9 VALUE 1.\n       01  WS-B PIC 9 VALUE 0.\n"
            ),
            procedure=(
                "       MAIN-PARA.\n"
                "           ACCEPT WS-B\n"
                "           IF WS-A = 1\n"
                "               DISPLAY WS-B\n"
                "               IF WS-B = 2\n"
                "                   DISPLAY 'TWO'\n"
                "               END-IF\n"
                "           END-IF\n"
                "           STOP RUN.\n"
            ),
        )
        result = parse(source, recovery=FAIL_FAST, filename="bodyiso.cbl")
        assert result.ast is not None, result.errors
        report = InputDependenceAnalyzer().analyze(result.ast)
        outer = report.decision("IF", _line_of(source, "IF WS-A = 1"))
        inner = report.decision("IF", _line_of(source, "IF WS-B = 2"))
        assert outer is not None and outer.input_dependent is False
        assert inner is not None and inner.input_dependent is True

    def test_statement_tokens_skips_nested_statement_object(self) -> None:
        loc = SourceLocation(1, 1)
        inner_stmt = DisplayStatement(loc)
        inner_stmt.display_items = ["WS-INNER-SECRET"]
        outer_stmt = DisplayStatement(loc)
        outer_stmt.display_items = ["WS-OUTER-VISIBLE"]
        outer_stmt.extra_nested = [inner_stmt]  # type: ignore[attr-defined]
        tokens = _statement_tokens(outer_stmt)
        assert "WS-OUTER-VISIBLE" in tokens
        assert "WS-INNER-SECRET" not in tokens


# ---------------------------------------------------------------------------
# Gap 11: field_widening.py
# ---------------------------------------------------------------------------


class TestFieldWideningEdgeCases:
    def test_layout_redefines_when_widened_record_redefines_another(self) -> None:
        source = program(
            program_id="REDEFPGM",
            working_storage=(
                "       01  REC-A.\n"
                "           05  A-KEY           PIC X(5).\n"
                "           05  A-VAL           PIC 9(5).\n"
                "       01  REC-B REDEFINES REC-A.\n"
                "           05  B-KEY           PIC X(5).\n"
                "           05  B-VAL           PIC 9(5).\n"
                "       01  WS-OUT              PIC 9(5).\n"
            ),
            procedure=(
                "       MAIN-PARA.\n           MOVE B-VAL TO WS-OUT\n           STOP RUN.\n"
            ),
        )
        result = parse(source, recovery=FAIL_FAST, filename="redefpgm.cbl")
        assert result.ast is not None, result.errors
        flow = FieldFlowAnalyzer().analyze(result.ast)
        graph = LineageGraph([flow])
        widen = FieldWideningAnalyzer(graph).analyze(
            "B-VAL", "9(7)", program="REDEFPGM"
        )
        layout_warnings = [
            f
            for f in widen.findings
            if f.kind == "layout" and f.severity == "warning" and f.field == "REC-A"
        ]
        assert len(layout_warnings) == 1, widen.findings
        assert "REC-B REDEFINES REC-A" in layout_warnings[0].message
        assert "REC-A" in layout_warnings[0].message
