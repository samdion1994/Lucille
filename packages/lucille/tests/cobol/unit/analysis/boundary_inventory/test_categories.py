"""Boundary inventory: files, reachability, CALL arguments, SQL and ACCEPT."""

from __future__ import annotations

from lucille.cobol import parse_cobol
from lucille.cobol.analysis.boundary_inventory import (
    BoundaryInventoryAnalyzer,
)
from lucille.cobol.generators import ProgramLayoutIndex
from tests.cobol._builders import FAIL_FAST, parse
from tests.cobol.unit.analysis.boundary_inventory._helpers import (
    _analyze,
)


class TestFileOps:
    def test_read_write_open_close_over_file_operations_sample(self):
        _, _, report = _analyze(
            open("tests/cobol/samples/file_operations.cbl").read(),
            "file_operations.cbl",
        )
        categories = {b.ref.category for b in report.boundaries}
        assert categories >= {
            "OPEN",
            "CLOSE",
            "READ",
            "WRITE",
            "REWRITE",
            "START",
            "DELETE",
        }
        # OPT-FILE's SELECT has no matching FD in this fixture -- a known,
        # pre-existing gap surfaced by ProgramLayoutIndex itself (Phase 1)
        # and merged into this report; not a Phase 2 resolution failure.
        assert report.unresolved == [
            "file 'OPT-FILE' has a SELECT but no matching FD/SD record"
        ]

        reads = [b for b in report.boundaries if b.ref.category == "READ"]
        assert all(b.direction == "IN" for b in reads)
        assert all(b.status_field for b in reads)

        writes = [b for b in report.boundaries if b.ref.category == "WRITE"]
        assert all(b.direction == "OUT" for b in writes)
        assert all(b.record_names for b in writes)

        opens = [b for b in report.boundaries if b.ref.category == "OPEN"]
        assert all(b.direction == "STATUS_ONLY" for b in opens)

    def test_write_and_rewrite_key_on_the_record_not_the_fd(self):
        # WRITE/REWRITE syntax names the *record*; the key must reflect that
        # (this is exactly the record_named() gap found during development).
        _, _, report = _analyze(
            open("tests/cobol/samples/file_operations.cbl").read(),
            "file_operations.cbl",
        )
        rewrite = next(b for b in report.boundaries if b.ref.category == "REWRITE")
        assert rewrite.ref.key == "IDX-RECORD"
        assert rewrite.record_names == ["IDX-RECORD"]

    def test_at_end_and_invalid_key_handlers_detected(self):
        _, _, report = _analyze(
            open("tests/cobol/samples/file_operations.cbl").read(),
            "file_operations.cbl",
        )
        reads = [b for b in report.boundaries if b.ref.category == "READ"]
        assert any("AT_END" in b.handlers for b in reads)
        assert any("INVALID_KEY" in b.handlers for b in reads)


class TestNestedReachability:
    """A boundary hidden inside IF/EVALUATE/SEARCH bodies must not be missed
    -- the exact holes the 2026-07-09 silent-drop audit found elsewhere."""

    def test_read_inside_if_branch(self):
        source = """\
       IDENTIFICATION DIVISION.
       PROGRAM-ID. NESTIF.
       ENVIRONMENT DIVISION.
       INPUT-OUTPUT SECTION.
       FILE-CONTROL.
           SELECT F1 ASSIGN TO 'F1.DAT'.
       DATA DIVISION.
       FILE SECTION.
       FD  F1.
       01  F1-REC              PIC X(10).
       WORKING-STORAGE SECTION.
       01  WS-FLAG             PIC X.
       PROCEDURE DIVISION.
       MAIN-PARA.
           IF WS-FLAG = 'Y'
               READ F1
           ELSE
               DISPLAY 'NO'
           END-IF.
"""
        _, _, report = _analyze(source, "nestif.cbl")
        reads = [b for b in report.boundaries if b.ref.category == "READ"]
        assert len(reads) == 1
        assert reads[0].ref.key == "F1"

    def test_call_inside_evaluate_when(self):
        source = """\
       IDENTIFICATION DIVISION.
       PROGRAM-ID. NESTEVAL.
       DATA DIVISION.
       WORKING-STORAGE SECTION.
       01  WS-CODE             PIC 9.
       PROCEDURE DIVISION.
       MAIN-PARA.
           EVALUATE WS-CODE
               WHEN 1
                   CALL 'PGMA'
               WHEN OTHER
                   CALL 'PGMB'
           END-EVALUATE.
"""
        _, _, report = _analyze(source, "nesteval.cbl")
        calls = {b.ref.key for b in report.boundaries if b.ref.category == "CALL"}
        assert calls == {"PGMA", "PGMB"}

    def test_read_inside_search_when(self):
        source = """\
       IDENTIFICATION DIVISION.
       PROGRAM-ID. NESTSEARCH.
       ENVIRONMENT DIVISION.
       INPUT-OUTPUT SECTION.
       FILE-CONTROL.
           SELECT F1 ASSIGN TO 'F1.DAT'.
       DATA DIVISION.
       FILE SECTION.
       FD  F1.
       01  F1-REC              PIC X(10).
       WORKING-STORAGE SECTION.
       01  WS-TABLE.
           05  WS-ITEM OCCURS 3 TIMES PIC X(5).
       01  WS-IDX               PIC 9 USAGE INDEX.
       PROCEDURE DIVISION.
       MAIN-PARA.
           SEARCH WS-ITEM
               AT END DISPLAY 'NOT FOUND'
               WHEN WS-ITEM (WS-IDX) = 'X'
                   READ F1
           END-SEARCH.
"""
        _, _, report = _analyze(source, "nestsearch.cbl")
        reads = [b for b in report.boundaries if b.ref.category == "READ"]
        assert len(reads) == 1


class TestCallArgumentDirectionLadder:
    def test_by_content_and_by_value_are_always_out(self):
        source = """\
       IDENTIFICATION DIVISION.
       PROGRAM-ID. CONTENTMODE.
       DATA DIVISION.
       WORKING-STORAGE SECTION.
       01  WS-A                PIC 9(5).
       01  WS-B                PIC 9(5).
       PROCEDURE DIVISION.
       MAIN-PARA.
           CALL 'SUB' USING BY CONTENT WS-A BY VALUE WS-B.
"""
        _, _, report = _analyze(source, "contentmode.cbl")
        call = next(b for b in report.boundaries if b.ref.category == "CALL")
        by_name = {a.name: a for a in call.call_args}
        assert by_name["WS-A"].direction == "OUT"
        assert by_name["WS-A"].provenance == "by-content-rule"
        assert by_name["WS-B"].direction == "OUT"
        assert by_name["WS-B"].provenance == "by-content-rule"

    def test_by_content_scopes_to_its_own_phrase_only(self):
        # BY CONTENT applies to every argument up to the next BY-phrase --
        # a bare comma does not reset it, but a new BY REFERENCE does.
        source = """\
       IDENTIFICATION DIVISION.
       PROGRAM-ID. CONTENTSCOPE.
       DATA DIVISION.
       WORKING-STORAGE SECTION.
       01  WS-A                PIC 9(5).
       01  WS-B                PIC 9(5).
       PROCEDURE DIVISION.
       MAIN-PARA.
           CALL 'SUB' USING BY CONTENT WS-A BY REFERENCE WS-B.
"""
        _, _, report = _analyze(source, "contentscope.cbl")
        call = next(b for b in report.boundaries if b.ref.category == "CALL")
        by_name = {a.name: a for a in call.call_args}
        assert by_name["WS-A"].passing_mode == "CONTENT"
        assert by_name["WS-B"].passing_mode == "REFERENCE"

    def test_caller_dataflow_out_in_and_bidirectional(self):
        source = """\
       IDENTIFICATION DIVISION.
       PROGRAM-ID. DATAFLOW.
       DATA DIVISION.
       WORKING-STORAGE SECTION.
       01  WS-OUT-ARG          PIC 9(5).
       01  WS-IN-ARG           PIC 9(5).
       01  WS-BOTH-ARG         PIC 9(5).
       PROCEDURE DIVISION.
       MAIN-PARA.
           MOVE 5 TO WS-OUT-ARG
           MOVE 1 TO WS-BOTH-ARG
           CALL 'SUB' USING WS-OUT-ARG WS-IN-ARG WS-BOTH-ARG
           DISPLAY WS-IN-ARG
           DISPLAY WS-BOTH-ARG.
"""
        _, _, report = _analyze(source, "dataflow.cbl")
        call = next(b for b in report.boundaries if b.ref.category == "CALL")
        by_name = {a.name: a for a in call.call_args}
        assert by_name["WS-OUT-ARG"].direction == "OUT"
        assert by_name["WS-OUT-ARG"].provenance == "caller-dataflow"
        assert by_name["WS-IN-ARG"].direction == "IN"
        assert by_name["WS-BOTH-ARG"].direction == "BIDIRECTIONAL"

    def test_no_surrounding_dataflow_falls_back_to_assumed_bidirectional(self):
        source = """\
       IDENTIFICATION DIVISION.
       PROGRAM-ID. NODATAFLOW.
       DATA DIVISION.
       WORKING-STORAGE SECTION.
       01  WS-ARG              PIC 9(5).
       PROCEDURE DIVISION.
       MAIN-PARA.
           CALL 'SUB' USING WS-ARG.
"""
        _, _, report = _analyze(source, "nodataflow.cbl")
        call = next(b for b in report.boundaries if b.ref.category == "CALL")
        arg = call.call_args[0]
        assert arg.direction == "BIDIRECTIONAL"
        assert arg.provenance == "assumed-bidirectional"

    def test_callee_source_rung_uses_arithmetic_writes_not_just_move(self):
        # subprogram_demo.cbl's CALCULATOR computes its result via COMPUTE,
        # not MOVE -- the write-detection must generalize beyond MOVE.
        result = parse_cobol("tests/cobol/samples/subprogram_demo.cbl")
        assert result.ast is not None
        caller = result.ast
        calculator = caller.contained_programs[0]
        assert calculator.program_name == "CALCULATOR"
        caller_index = ProgramLayoutIndex.build(caller)
        calc_index = ProgramLayoutIndex.build(calculator)

        report = BoundaryInventoryAnalyzer().analyze(
            caller,
            caller_index,
            callee_indexes={"CALCULATOR": calc_index},
            callee_asts={"CALCULATOR": calculator},
        )
        call = next(b for b in report.boundaries if b.ref.category == "CALL")
        by_name = {a.name: a for a in call.call_args}
        # LK-RESULT (5th LINKAGE item, position 3) is written via
        # COMPUTE LK-RESULT = ... in every EVALUATE arm -> IN.
        assert by_name["WS-RESULT"].direction == "IN"
        assert by_name["WS-RESULT"].provenance == "callee-source"
        # LK-NUM1/LK-NUM2/LK-OPERATION are only ever read by CALCULATOR -> OUT.
        assert by_name["WS-INPUT-NUM1"].direction == "OUT"

    def test_giving_and_returning_parameters_are_always_in(self):
        source = """\
       IDENTIFICATION DIVISION.
       PROGRAM-ID. GIVINGCALL.
       DATA DIVISION.
       WORKING-STORAGE SECTION.
       01  WS-RESULT           PIC 9(5).
       PROCEDURE DIVISION.
       MAIN-PARA.
           CALL 'SUB' GIVING WS-RESULT.
"""
        _, _, report = _analyze(source, "givingcall.cbl")
        call = next(b for b in report.boundaries if b.ref.category == "CALL")
        assert any(
            a.name == "WS-RESULT"
            and a.direction == "IN"
            and a.provenance == "giving-parameter"
            for a in call.call_args
        )


class TestCallerDataflowReadsInWriteShapedStatements:
    """Issue #268: a CALL argument read after the CALL by ADD / COMPUTE /
    STRING / MULTIPLY / SUBTRACT (a *write-shaped* statement) was graded OUT,
    because only MOVE's ``.source`` counted as a read."""

    HEADER = """\
       IDENTIFICATION DIVISION.
       PROGRAM-ID. WSREADS.
       DATA DIVISION.
       WORKING-STORAGE SECTION.
       01  WS-A                PIC 9(4).
       01  WS-B                PIC 9(4).
       01  WS-C                PIC 9(4).
       01  WS-D                PIC X(4).
       01  WS-E                PIC X.
       01  WS-P                PIC 99.
       01  WS-T                PIC 9(4).
       01  WS-OUT              PIC X(10).
       PROCEDURE DIVISION.
       MAIN-PARA.
"""

    def _args(self, body: str) -> dict:
        _, _, report = _analyze(self.HEADER + body, "wsreads.cbl")
        call = next(b for b in report.boundaries if b.ref.category == "CALL")
        return {a.name: a for a in call.call_args}

    def test_issue_268_repro_add_compute_string_read_the_args(self):
        args = self._args("""\
           MOVE 1 TO WS-A
           MOVE 2 TO WS-B
           MOVE 'X' TO WS-D
           CALL 'SUBA' USING WS-A WS-B WS-D
           ADD WS-A TO WS-T
           COMPUTE WS-T = WS-B * 2
           STRING WS-D DELIMITED BY SIZE INTO WS-OUT.
""")
        for name in ("WS-A", "WS-B", "WS-D"):
            assert args[name].direction == "BIDIRECTIONAL", name
            assert args[name].provenance == "caller-dataflow", name

    def test_to_from_by_into_targets_without_giving_are_read(self):
        args = self._args("""\
           MOVE 1 TO WS-A WS-B WS-C
           CALL 'SUBA' USING WS-A WS-B WS-C
           ADD 1 TO WS-A
           MULTIPLY 3 BY WS-B
           DIVIDE 2 INTO WS-C.
""")
        for name in ("WS-A", "WS-B", "WS-C"):
            assert args[name].direction == "BIDIRECTIONAL", name

    def test_subtract_from_target_without_giving_is_read(self):
        args = self._args("""\
           MOVE 1 TO WS-A
           CALL 'SUBA' USING WS-A
           SUBTRACT 1 FROM WS-A.
""")
        assert args["WS-A"].direction == "BIDIRECTIONAL"

    def test_giving_receiver_is_written_not_read(self):
        # WS-A is only stored into by GIVING after the call -> still OUT.
        args = self._args("""\
           MOVE 1 TO WS-A
           CALL 'SUBA' USING WS-A
           ADD WS-B TO WS-C GIVING WS-A.
""")
        assert args["WS-A"].direction == "OUT"
        assert args["WS-A"].provenance == "caller-dataflow"

    def test_to_operand_with_giving_is_read_not_written(self):
        # ``ADD 1 TO WS-A GIVING WS-T`` reads WS-A and stores only WS-T, so
        # WS-A (written before the call) is BIDIRECTIONAL, not OUT.
        args = self._args("""\
           MOVE 1 TO WS-A
           CALL 'SUBA' USING WS-A
           ADD 1 TO WS-A GIVING WS-T.
""")
        assert args["WS-A"].direction == "BIDIRECTIONAL"
        assert args["WS-A"].provenance == "caller-dataflow"

    def test_unstring_source_and_string_pointer_are_read(self):
        args = self._args("""\
           MOVE 'A,B' TO WS-OUT
           MOVE 1 TO WS-P
           CALL 'SUBA' USING WS-OUT WS-P
           STRING 'Z' DELIMITED BY SIZE INTO WS-D
               WITH POINTER WS-P
           UNSTRING WS-OUT DELIMITED BY ',' INTO WS-D.
""")
        assert args["WS-OUT"].direction == "BIDIRECTIONAL"
        assert args["WS-P"].direction == "BIDIRECTIONAL"

    def test_set_up_by_and_initialize_replacing_read(self):
        args = self._args("""\
           MOVE 1 TO WS-P WS-A
           CALL 'SUBA' USING WS-P WS-A
           SET WS-P UP BY 1
           INITIALIZE WS-T REPLACING NUMERIC DATA BY WS-A.
""")
        assert args["WS-P"].direction == "BIDIRECTIONAL"
        assert args["WS-A"].direction == "BIDIRECTIONAL"

    def test_unknown_write_shaped_type_degrades_to_assumed_bidirectional(self):
        source = (
            self.HEADER
            + """\
           MOVE 1 TO WS-A
           CALL 'SUBA' USING WS-A
           MOVE WS-A TO WS-T.
"""
        )
        result = parse(source, recovery=FAIL_FAST, filename="wsreads.cbl")
        assert result.ast is not None
        index = ProgramLayoutIndex.build(result.ast)
        statements = list(result.ast.get_all_statements())

        class _OpaqueWrite:
            # A write-shaped type this module has no read list for.
            def __init__(self) -> None:
                self.targets = ["WS-T"]
                self.operands = ["WS-A", "WS-T"]

        statements[-1] = _OpaqueWrite()
        call_pos = next(
            i for i, s in enumerate(statements) if type(s).__name__ == "CallStatement"
        )
        direction, provenance = BoundaryInventoryAnalyzer._caller_dataflow_direction(
            "WS-A", index, statements, call_pos
        )
        assert (direction, provenance) == ("BIDIRECTIONAL", "assumed-bidirectional")


class TestDynamicCall:
    def test_dynamic_call_keys_on_uppercased_identifier(self):
        source = """\
       IDENTIFICATION DIVISION.
       PROGRAM-ID. DYNCALLTEST.
       DATA DIVISION.
       WORKING-STORAGE SECTION.
       01  ws-dynprog          PIC X(8) VALUE 'SUBPROG'.
       PROCEDURE DIVISION.
       MAIN-PARA.
           CALL ws-dynprog.
"""
        _, _, report = _analyze(source, "dyncalltest.cbl")
        dyncall = next(b for b in report.boundaries if b.ref.category == "DYNCALL")
        assert dyncall.ref.key == "WS-DYNPROG"


class TestSql:
    def test_select_is_in_insert_is_out(self):
        result = parse_cobol("tests/cobol/samples/ibm_extensions.cbl")
        assert result.ast is not None
        index = ProgramLayoutIndex.build(result.ast)
        report = BoundaryInventoryAnalyzer().analyze(result.ast, index)
        sql_boundaries = [b for b in report.boundaries if b.ref.category == "SQL"]
        assert sql_boundaries
        assert any(b.direction == "IN" for b in sql_boundaries)
        assert any(b.direction == "OUT" for b in sql_boundaries)
        assert all(b.status_field == "SQLCODE" for b in sql_boundaries)

    def test_sql_keys_are_unique_shortest_prefixes(self):
        result = parse_cobol("tests/cobol/samples/ibm_extensions.cbl")
        index = ProgramLayoutIndex.build(result.ast)
        report = BoundaryInventoryAnalyzer().analyze(result.ast, index)
        keys = [b.ref.key for b in report.boundaries if b.ref.category == "SQL"]
        assert len(keys) == len(set(keys)), f"SQL keys must be unique: {keys}"

    def test_structure_qualified_host_variable_keeps_its_qualifier(self):
        """Issue #366: `:REC-A.AMT` resolves to REC-A's AMT, not the bare
        (ambiguous) AMT the parser leaves in host_variables."""
        source = """       IDENTIFICATION DIVISION.
       PROGRAM-ID. QUALSQL.
       DATA DIVISION.
       WORKING-STORAGE SECTION.
       01 REC-A.
          05 AMT PIC S9(5) COMP-3.
       01 REC-B.
          05 AMT PIC S9(5) COMP-3.
       PROCEDURE DIVISION.
           EXEC SQL SELECT C1 INTO :REC-A.AMT FROM T1 END-EXEC.
           IF AMT OF REC-B > 0
              DISPLAY 'X'
           END-IF.
           GOBACK.
"""
        _, _, report = _analyze(source)
        sql = [b for b in report.boundaries if b.ref.category == "SQL"]
        assert len(sql) == 1
        assert sql[0].record_names == ["REC-A.AMT"]
        assert not [u for u in report.unresolved if "SQL host variable" in u]


class TestAccept:
    def test_console_accept_is_a_boundary(self):
        source = """\
       IDENTIFICATION DIVISION.
       PROGRAM-ID. ACCEPTTEST.
       DATA DIVISION.
       WORKING-STORAGE SECTION.
       01  WS-REPLY            PIC X.
       PROCEDURE DIVISION.
       MAIN-PARA.
           ACCEPT WS-REPLY.
"""
        _, _, report = _analyze(source, "accepttest.cbl")
        accepts = [b for b in report.boundaries if b.ref.category == "ACCEPT"]
        assert len(accepts) == 1
        assert accepts[0].direction == "IN"
        assert accepts[0].record_names == ["WS-REPLY"]

    def test_non_interactive_accept_is_not_a_boundary(self):
        source = """\
       IDENTIFICATION DIVISION.
       PROGRAM-ID. ACCEPTDATE.
       DATA DIVISION.
       WORKING-STORAGE SECTION.
       01  WS-TODAY            PIC 9(6).
       PROCEDURE DIVISION.
       MAIN-PARA.
           ACCEPT WS-TODAY FROM DATE.
"""
        _, _, report = _analyze(source, "acceptdate.cbl")
        assert [b for b in report.boundaries if b.ref.category == "ACCEPT"] == []

    def test_system_accept_with_a_format_qualifier_is_not_a_boundary(self):
        # lucille.cobol keeps the qualifier in from_source ("DATE YYYYMMDD",
        # "DAY YYYYDDD"); compared whole, the commonest date idiom read as
        # console input, so gen-fixtures generated stdin data for it and
        # lucille mock reported a boundary key mismatch.
        source = """\
       IDENTIFICATION DIVISION.
       PROGRAM-ID. ACCEPTFMT.
       DATA DIVISION.
       WORKING-STORAGE SECTION.
       01  WS-TODAY            PIC 9(8).
       01  WS-JULIAN           PIC 9(7).
       PROCEDURE DIVISION.
       MAIN-PARA.
           ACCEPT WS-TODAY FROM DATE YYYYMMDD
           ACCEPT WS-JULIAN FROM DAY YYYYDDD.
"""
        _, _, report = _analyze(source, "acceptfmt.cbl")
        assert [b for b in report.boundaries if b.ref.category == "ACCEPT"] == []
        assert report.unresolved == []


class TestDisplayIsNotABoundary:
    def test_display_produces_no_boundary(self):
        source = """\
       IDENTIFICATION DIVISION.
       PROGRAM-ID. DISPLAYTEST.
       PROCEDURE DIVISION.
       MAIN-PARA.
           DISPLAY 'HELLO'.
"""
        _, _, report = _analyze(source, "displaytest.cbl")
        assert report.boundaries == []
