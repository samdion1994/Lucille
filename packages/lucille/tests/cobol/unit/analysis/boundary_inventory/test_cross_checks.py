"""Boundary inventory: the I/O logger cross-check, layouts, conditions and EXEC keys."""

from __future__ import annotations

from lucille.cobol.analysis.boundary_inventory import (
    BoundaryInventoryAnalyzer,
    _condition_field_names,
    _condition_read_names,
)
from lucille.cobol.analysis.io_logger import IOLogger
from lucille.cobol.generators import ProgramLayoutIndex
from lucille.cobol.models.ast_base import SourceLocation
from lucille.cobol.models.statements.base import ArithmeticExpression, FunctionCall
from lucille.cobol.models.statements.control import EvaluateStatement
from tests.cobol._builders import FAIL_FAST, parse
from tests.cobol.unit.analysis.boundary_inventory._helpers import (
    _analyze,
)


class TestIOLoggerCrossCheck:
    """Two independent walks over the same sample must agree on the set of
    file operations -- IOLogger (pre-existing) and BoundaryInventoryAnalyzer
    (this phase)."""

    def test_file_operation_counts_agree_with_io_logger(self):
        source = open("tests/cobol/samples/file_operations.cbl").read()
        result = parse(source, recovery=FAIL_FAST, filename="file_operations.cbl")
        assert result.ast is not None
        index = ProgramLayoutIndex.build(result.ast)
        report = BoundaryInventoryAnalyzer().analyze(result.ast, index)

        io_report = IOLogger().analyze(result.ast)
        # IOLogger's `.operation` is mode-qualified for OPEN ("OPEN INPUT",
        # "OPEN OUTPUT", "OPEN I-O"); take the base verb for comparison.
        io_ops = {op.operation.split()[0] for op in io_report.file_operations}
        boundary_categories = {
            b.ref.category
            for b in report.boundaries
            if b.ref.category
            in (
                "READ",
                "WRITE",
                "REWRITE",
                "OPEN",
                "CLOSE",
                "DELETE",
                "START",
                "UNLOCK",
            )
        }
        # Every file-op category IOLogger saw, this inventory saw too.
        assert io_ops <= boundary_categories


class TestLayoutIndexUnresolvedPropagation:
    """ProgramLayoutIndex.unresolved (Phase 1 gaps -- an unownable FILE
    SECTION record, a SELECT with no matching FD/SD) must ride along on the
    BoundaryReport, not be silently lost between phases."""

    def test_index_unresolved_is_merged_into_the_report(self):
        source = """\
       IDENTIFICATION DIVISION.
       PROGRAM-ID. GHOSTFILE.
       ENVIRONMENT DIVISION.
       INPUT-OUTPUT SECTION.
       FILE-CONTROL.
           SELECT GHOST-FILE ASSIGN TO 'GHOST.DAT'.
       DATA DIVISION.
       WORKING-STORAGE SECTION.
       01  WS-DUMMY            PIC X.
       PROCEDURE DIVISION.
       MAIN-PARA.
           DISPLAY 'HI'.
"""
        result = parse(source, recovery=FAIL_FAST, filename="ghostfile.cbl")
        assert result.ast is not None
        index = ProgramLayoutIndex.build(result.ast)
        assert index.unresolved  # sanity: the index itself found the gap

        report = BoundaryInventoryAnalyzer().analyze(result.ast, index)
        assert report.unresolved == index.unresolved


class TestConditionFieldNamesExpressionTrees:
    """`_condition_field_names`/`_condition_read_names` against hand-built
    AST nodes exercising the ``str | CobolExpression`` shapes
    ``EvaluateStatement.subjects``/``ConditionalExpression`` operands are
    typed for. The current parser only ever produces bare strings for these
    (arithmetic sub-expressions are flattened to text before they reach the
    condition tree), so this is regression coverage for the documented type
    contract itself -- a future parser change that starts building real
    nested expressions must not silently go unread by the CALL
    argument-direction ladder the way a plain string subject already is.
    """

    def test_evaluate_subject_that_is_an_expression_is_still_read(self):
        loc = SourceLocation(line=1, column=1)
        arithmetic = ArithmeticExpression("+", loc)
        arithmetic.set_left_operand("WS-RC")
        arithmetic.set_right_operand("0")

        stmt = EvaluateStatement(loc)
        stmt.add_subject(arithmetic)

        assert _condition_read_names(stmt) == ["WS-RC", "0"]

    def test_function_call_arguments_are_read(self):
        loc = SourceLocation(line=1, column=1)
        call = FunctionCall("UPPER-CASE", loc)
        call.add_argument("WS-NAME")

        assert _condition_field_names(call) == ["WS-NAME"]

    def test_nested_arithmetic_operand_inside_a_comparison_is_read(self):
        from lucille.cobol.models.statements.base import ConditionalExpression

        loc = SourceLocation(line=1, column=1)
        arithmetic = ArithmeticExpression("+", loc)
        arithmetic.set_left_operand("WS-A")
        arithmetic.set_right_operand("WS-B")

        comparison = ConditionalExpression("EQUAL", loc)
        comparison.set_left_operand(arithmetic)
        comparison.set_right_operand("WS-C")

        assert _condition_field_names(comparison) == ["WS-A", "WS-B", "WS-C"]


class TestCalleeSourceBindsByProcedureUsing:
    """Rung 2 matched the Nth argument to the callee's Nth LINKAGE 01 in
    declaration order; the formal parameter is the Nth name of its
    PROCEDURE DIVISION USING. With LINKAGE declared A, B, C and USING B C A,
    the argument the callee writes (the third) used to read OUT and the
    first IN."""

    _CALLEE = """       IDENTIFICATION DIVISION.
       PROGRAM-ID. SUB1.
       DATA DIVISION.
       LINKAGE SECTION.
       01 LK-A PIC X(4).
       01 LK-B PIC X(4).
       01 LK-C PIC X(4).
       PROCEDURE DIVISION USING LK-B LK-C LK-A.
           MOVE 'X' TO LK-A.
           GOBACK.
"""
    _CALLER = """       IDENTIFICATION DIVISION.
       PROGRAM-ID. MAIN1.
       DATA DIVISION.
       WORKING-STORAGE SECTION.
       01 WS-1 PIC X(4).
       01 WS-2 PIC X(4).
       01 WS-3 PIC X(4).
       PROCEDURE DIVISION.
       P1.
           CALL 'SUB1' USING WS-1 WS-2 WS-3.
           GOBACK.
"""

    def test_directions_follow_using_order(self):
        callee = parse(self._CALLEE, recovery=FAIL_FAST).ast
        caller = parse(self._CALLER, recovery=FAIL_FAST).ast
        report = BoundaryInventoryAnalyzer().analyze(
            caller,
            ProgramLayoutIndex.build(caller),
            callee_indexes={"SUB1": ProgramLayoutIndex.build(callee)},
            callee_asts={"SUB1": callee},
        )
        (boundary,) = report.boundaries
        assert [(a.name, a.direction, a.provenance) for a in boundary.call_args] == [
            ("WS-1", "OUT", "callee-source"),
            ("WS-2", "OUT", "callee-source"),
            ("WS-3", "IN", "callee-source"),
        ]


class TestMultiLineExecKeys:
    """Two multi-line EXEC sites whose text agrees up to a line break must
    still get distinct keys: the uniqueness check compared the
    whitespace-collapsed key against the other sites' RAW text, so a
    prefix spanning a line break never matched and both sites were cut
    to the same key (CICSONLN's two SEND MAPs, differing only in
    ERASE/DATAONLY on their third line)."""

    def test_cics_sites_differing_after_a_line_break_get_distinct_keys(self):
        source = """\
       IDENTIFICATION DIVISION.
       PROGRAM-ID. CICSKEYS.
       DATA DIVISION.
       WORKING-STORAGE SECTION.
       01  WS-MAP-AREA         PIC X(100).
       PROCEDURE DIVISION.
       MAIN-PARA.
           EXEC CICS SEND MAP('CINQMAP') MAPSET('CINQSET')
               FROM(WS-MAP-AREA)
               ERASE
           END-EXEC
           EXEC CICS SEND MAP('CINQMAP') MAPSET('CINQSET')
               FROM(WS-MAP-AREA)
               DATAONLY
           END-EXEC
           GOBACK.
"""
        _, _, report = _analyze(source, "cicskeys.cbl")
        keys = [b.ref.key for b in report.boundaries if b.ref.category == "CICS"]
        assert len(keys) == 2
        assert len(set(keys)) == 2, f"CICS keys must be unique: {keys}"
        assert keys[0].endswith("ERASE")
        assert keys[1].endswith("DATAONLY")

    def test_sql_sites_differing_after_a_line_break_get_distinct_keys(self):
        source = """\
       IDENTIFICATION DIVISION.
       PROGRAM-ID. SQLKEYS.
       DATA DIVISION.
       WORKING-STORAGE SECTION.
           EXEC SQL INCLUDE SQLCA END-EXEC.
       01  WS-ID               PIC X(8).
       01  WS-NAME             PIC X(20).
       PROCEDURE DIVISION.
       MAIN-PARA.
           EXEC SQL
               UPDATE CUSTOMER
               SET NAME = :WS-NAME
               WHERE ID = :WS-ID
           END-EXEC
           EXEC SQL
               UPDATE CUSTOMER
               SET STATUS = 'X'
               WHERE ID = :WS-ID
           END-EXEC
           GOBACK.
"""
        _, _, report = _analyze(source, "sqlkeys.cbl")
        keys = [b.ref.key for b in report.boundaries if b.ref.category == "SQL"]
        assert len(keys) == 2
        assert len(set(keys)) == 2, f"SQL keys must be unique: {keys}"


class TestDynamicCallSentinelCandidates:
    def test_only_figurative_candidates_are_unresolved(self):
        _, _, report = _analyze(
            "       IDENTIFICATION DIVISION.\n"
            "       PROGRAM-ID. DISPATCH.\n"
            "       DATA DIVISION.\n"
            "       WORKING-STORAGE SECTION.\n"
            "       01 WS-PGM PIC X(8).\n"
            "       01 WS-ARG PIC X(4).\n"
            "       PROCEDURE DIVISION.\n"
            "       MAIN-LOGIC.\n"
            "           MOVE SPACES TO WS-PGM.\n"
            "           CALL WS-PGM USING WS-ARG.\n"
            "           STOP RUN.\n"
        )
        assert any(
            "dynamic CALL WS-PGM: no possible target values resolved" in note
            for note in report.unresolved
        )
