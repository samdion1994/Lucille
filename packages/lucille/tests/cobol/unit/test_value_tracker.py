"""Unit tests for DynamicCallAnalyzer (value_tracker.py).

Covers:
- Initial VALUE clause collection from data items
- MOVE statement tracking (literal -> variable)
- MOVE statement tracking (variable -> variable propagation)
- Figurative constant handling (ZERO, SPACE, LOW-VALUE, HIGH-VALUE)
- Dynamic CALL possible_values population
- Multiple MOVE assignments accumulate values
- get_variable_values() and get_all_tracked_variables() public API
- Analyze resets state between calls
"""

from typing import Any

import pytest

from lucille.cobol.analysis import DynamicCallAnalyzer
from lucille.cobol.models.ast_base import SourceLocation
from lucille.cobol.models.statements.call import CallStatement
from tests.cobol._builders import FAIL_FAST, parse, program

BOILERPLATE_HEADER = """\
       IDENTIFICATION DIVISION.
       PROGRAM-ID. TEST.
       DATA DIVISION.
       WORKING-STORAGE SECTION.
"""

BOILERPLATE_PROC = """\
       PROCEDURE DIVISION.
       MAIN-PARA.
"""


class TestDynamicCallAnalyzerInit:
    """Tests for analyzer initialization and state reset."""

    def test_fresh_analyzer_has_no_tracked_vars(self):
        analyzer = DynamicCallAnalyzer()
        assert analyzer.get_all_tracked_variables() == []

    def test_get_variable_values_unknown_var(self):
        analyzer = DynamicCallAnalyzer()
        assert analyzer.get_variable_values("NO-SUCH-VAR") == []

    def test_analyze_resets_state_between_calls(self):
        source1 = (
            BOILERPLATE_HEADER
            + "       01 PROG-NAME PIC X(8) VALUE 'FIRST'.\n"
            + BOILERPLATE_PROC
            + "           CALL PROG-NAME.\n"
            + "           STOP RUN.\n"
        )
        source2 = (
            BOILERPLATE_HEADER
            + "       01 PROG-NAME PIC X(8) VALUE 'SECOND'.\n"
            + BOILERPLATE_PROC
            + "           CALL PROG-NAME.\n"
            + "           STOP RUN.\n"
        )
        analyzer = DynamicCallAnalyzer()
        ast1 = parse(source1, recovery=FAIL_FAST).ast
        analyzer.analyze(ast1)

        ast2 = parse(source2, recovery=FAIL_FAST).ast
        analyzer.analyze(ast2)
        vals_second = analyzer.get_variable_values("PROG-NAME")

        # After the second analyze() call the state must be fully reset:
        # only "SECOND" should be present, "FIRST" must be gone.
        assert "SECOND" in vals_second
        assert "FIRST" not in vals_second


class TestInitialValueCollection:
    """Tests for VALUE clause collection from data items."""

    def test_single_value_clause_collected(self):
        source = (
            BOILERPLATE_HEADER
            + "       01 PROG-NAME PIC X(8) VALUE 'MYPROG'.\n"
            + BOILERPLATE_PROC
            + "           CALL PROG-NAME.\n"
            + "           STOP RUN.\n"
        )
        analyzer = DynamicCallAnalyzer()
        ast = parse(source, recovery=FAIL_FAST).ast
        analyzer.analyze(ast)
        values = analyzer.get_variable_values("PROG-NAME")
        assert "MYPROG" in values

    def test_value_clause_uppercase_lookup(self):
        """Variable name lookup should be case-insensitive."""
        source = (
            BOILERPLATE_HEADER
            + "       01 PROG-NAME PIC X(8) VALUE 'MYPROG'.\n"
            + BOILERPLATE_PROC
            + "           CALL PROG-NAME.\n"
            + "           STOP RUN.\n"
        )
        analyzer = DynamicCallAnalyzer()
        ast = parse(source, recovery=FAIL_FAST).ast
        analyzer.analyze(ast)
        assert analyzer.get_variable_values(
            "prog-name"
        ) == analyzer.get_variable_values("PROG-NAME")

    def test_get_all_tracked_variables_after_value_clause(self):
        source = (
            BOILERPLATE_HEADER
            + "       01 PROG-NAME PIC X(8) VALUE 'MYPROG'.\n"
            + "       01 OTHER-VAR PIC X(8) VALUE 'OTHER'.\n"
            + BOILERPLATE_PROC
            + "           CALL PROG-NAME.\n"
            + "           STOP RUN.\n"
        )
        analyzer = DynamicCallAnalyzer()
        ast = parse(source, recovery=FAIL_FAST).ast
        analyzer.analyze(ast)
        tracked = analyzer.get_all_tracked_variables()
        assert "PROG-NAME" in tracked
        assert "OTHER-VAR" in tracked


class TestMoveStatementTracking:
    """Tests for MOVE statement value tracking."""

    def test_move_literal_to_variable_tracked(self):
        source = (
            BOILERPLATE_HEADER
            + "       01 PROG-NAME PIC X(8).\n"
            + BOILERPLATE_PROC
            + "           MOVE 'SUBPROG' TO PROG-NAME.\n"
            + "           CALL PROG-NAME.\n"
            + "           STOP RUN.\n"
        )
        analyzer = DynamicCallAnalyzer()
        ast = parse(source, recovery=FAIL_FAST).ast
        analyzer.analyze(ast)
        values = analyzer.get_variable_values("PROG-NAME")
        assert "SUBPROG" in values

    def test_multiple_moves_accumulate_values(self):
        source = (
            BOILERPLATE_HEADER
            + "       01 PROG-NAME PIC X(8).\n"
            + "       01 FLAG PIC 9.\n"
            + BOILERPLATE_PROC
            + "           MOVE 'PROG-A' TO PROG-NAME.\n"
            + "           CALL PROG-NAME.\n"
            + "           MOVE 'PROG-B' TO PROG-NAME.\n"
            + "           CALL PROG-NAME.\n"
            + "           STOP RUN.\n"
        )
        analyzer = DynamicCallAnalyzer()
        ast = parse(source, recovery=FAIL_FAST).ast
        analyzer.analyze(ast)
        values = analyzer.get_variable_values("PROG-NAME")
        assert "PROG-A" in values
        assert "PROG-B" in values

    def test_move_variable_to_variable_propagates(self):
        source = (
            BOILERPLATE_HEADER
            + "       01 SOURCE-VAR PIC X(8) VALUE 'ORIG-PROG'.\n"
            + "       01 DEST-VAR PIC X(8).\n"
            + BOILERPLATE_PROC
            + "           MOVE SOURCE-VAR TO DEST-VAR.\n"
            + "           CALL DEST-VAR.\n"
            + "           STOP RUN.\n"
        )
        analyzer = DynamicCallAnalyzer()
        ast = parse(source, recovery=FAIL_FAST).ast
        analyzer.analyze(ast)
        values = analyzer.get_variable_values("DEST-VAR")
        assert "ORIG-PROG" in values


class TestDynamicCallPopulation:
    """Tests for dynamic CALL possible_values population."""

    def test_dynamic_call_populated_from_value_clause(self):
        source = (
            BOILERPLATE_HEADER
            + "       01 PROG-NAME PIC X(8) VALUE 'MYPROG'.\n"
            + BOILERPLATE_PROC
            + "           CALL PROG-NAME.\n"
            + "           STOP RUN.\n"
        )
        analyzer = DynamicCallAnalyzer()
        ast = parse(source, recovery=FAIL_FAST).ast
        analyzer.analyze(ast)

        calls = ast.find_statements("CALL")
        dynamic_calls = [c for c in calls if c.is_dynamic]
        assert len(dynamic_calls) >= 1
        assert "MYPROG" in dynamic_calls[0].possible_values

    def test_dynamic_call_populated_from_move(self):
        source = (
            BOILERPLATE_HEADER
            + "       01 PROG-NAME PIC X(8).\n"
            + BOILERPLATE_PROC
            + "           MOVE 'CALLED-PROG' TO PROG-NAME.\n"
            + "           CALL PROG-NAME.\n"
            + "           STOP RUN.\n"
        )
        analyzer = DynamicCallAnalyzer()
        ast = parse(source, recovery=FAIL_FAST).ast
        analyzer.analyze(ast)

        calls = ast.find_statements("CALL")
        dynamic_calls = [c for c in calls if c.is_dynamic]
        assert len(dynamic_calls) >= 1
        assert "CALLED-PROG" in dynamic_calls[0].possible_values

    def test_static_call_not_affected(self):
        source = (
            BOILERPLATE_HEADER
            + "       01 DUMMY PIC X.\n"
            + BOILERPLATE_PROC
            + "           CALL 'STATIC-PROG'.\n"
            + "           STOP RUN.\n"
        )
        analyzer = DynamicCallAnalyzer()
        ast = parse(source, recovery=FAIL_FAST).ast
        analyzer.analyze(ast)

        calls = ast.find_statements("CALL")
        static_calls = [c for c in calls if not c.is_dynamic]
        assert len(static_calls) >= 1
        # Static calls should have empty possible_values
        assert static_calls[0].possible_values == []


class TestExtractLiteralValue:
    """Tests for _extract_literal_value internal logic via public API."""

    def test_figurative_zero_tracked(self):
        source = (
            BOILERPLATE_HEADER
            + "       01 PROG-NAME PIC X(8).\n"
            + BOILERPLATE_PROC
            + "           MOVE ZERO TO PROG-NAME.\n"
            + "           CALL PROG-NAME.\n"
            + "           STOP RUN.\n"
        )
        analyzer = DynamicCallAnalyzer()
        ast = parse(source, recovery=FAIL_FAST).ast
        analyzer.analyze(ast)
        values = analyzer.get_variable_values("PROG-NAME")
        assert "0" in values

    def test_figurative_space_tracked(self):
        source = (
            BOILERPLATE_HEADER
            + "       01 PROG-NAME PIC X(8).\n"
            + BOILERPLATE_PROC
            + "           MOVE SPACE TO PROG-NAME.\n"
            + "           CALL PROG-NAME.\n"
            + "           STOP RUN.\n"
        )
        analyzer = DynamicCallAnalyzer()
        ast = parse(source, recovery=FAIL_FAST).ast
        analyzer.analyze(ast)
        values = analyzer.get_variable_values("PROG-NAME")
        assert " " in values

    def test_value_clause_figurative_constant_matches_move_of_same_constant(self):
        """Regression: a variable initialized ``VALUE SPACES`` and later also
        ``MOVE``d SPACES must collapse to one canonical value (" "), not
        survive as both the raw VALUE-clause keyword text ("SPACES") and the
        MOVE-resolved value (" "). Mirrors the real-world pattern in
        examples/cobol/legacy-application/cobol/JOBDISP.cbl, where
        WS-CALL-PROGRAM is declared ``VALUE SPACES`` and a later
        ``WHEN OTHER MOVE SPACES TO WS-CALL-PROGRAM`` branch feeds a dynamic
        CALL -- both routes into possible_values must agree.
        """
        source = (
            BOILERPLATE_HEADER
            + "       01 WS-CALL-PROGRAM PIC X(8) VALUE SPACES.\n"
            + BOILERPLATE_PROC
            + "           IF 1 = 2\n"
            + "               MOVE 'PROGA' TO WS-CALL-PROGRAM\n"
            + "           ELSE\n"
            + "               MOVE SPACES TO WS-CALL-PROGRAM\n"
            + "           END-IF\n"
            + "           CALL WS-CALL-PROGRAM.\n"
            + "           STOP RUN.\n"
        )
        analyzer = DynamicCallAnalyzer()
        ast = parse(source, recovery=FAIL_FAST).ast
        analyzer.analyze(ast)
        values = analyzer.get_variable_values("WS-CALL-PROGRAM")
        assert " " in values
        assert "SPACES" not in values

        calls = [
            stmt for stmt in ast.find_all_by_type("CallStatement") if stmt.is_dynamic
        ]
        assert len(calls) == 1
        assert " " in calls[0].possible_values
        assert "SPACES" not in calls[0].possible_values


class TestRedefinesOverlap:
    """Regression for #257: a write through a REDEFINES overlay changes the
    bytes a dynamic CALL reads, so its possible_values are not exhaustive."""

    ISSUE_SOURCE = """\
       IDENTIFICATION DIVISION.
       PROGRAM-ID. ANA7.
       DATA DIVISION.
       WORKING-STORAGE SECTION.
       01 WS-AREA     PIC X(8).
       01 WS-PGMN REDEFINES WS-AREA PIC X(8).
       01 WS-REC.
          05 WS-HDR   PIC X(2).
          05 WS-NM    PIC X(8).
       01 WS-REC2 REDEFINES WS-REC.
          05 FILLER   PIC X(2).
          05 WS-NM2   PIC X(8).
       PROCEDURE DIVISION.
           MOVE 'PGMY' TO WS-PGMN
           MOVE 'PGMZ' TO WS-AREA
           CALL WS-PGMN
           MOVE 'PGMA' TO WS-NM2
           MOVE 'XXPGMB' TO WS-REC
           CALL WS-NM2
           STOP RUN.
"""

    @staticmethod
    def _calls(source: str) -> dict:
        ast = parse(source, recovery=FAIL_FAST).ast
        DynamicCallAnalyzer().analyze(ast)
        return {
            c.called_program: c
            for c in ast.find_all_by_type("CallStatement")
            if c.is_dynamic
        }

    def test_move_to_the_redefined_item_marks_the_redefiner_incomplete(self):
        call = self._calls(self.ISSUE_SOURCE)["WS-PGMN"]
        assert call.possible_values == ["PGMY"]
        assert call.get_metadata("possible_values_incomplete") is True

    def test_move_to_a_redefined_group_marks_an_overlay_child_incomplete(self):
        call = self._calls(self.ISSUE_SOURCE)["WS-NM2"]
        assert call.possible_values == ["PGMA"]
        assert call.get_metadata("possible_values_incomplete") is True

    def test_move_to_the_redefiner_marks_the_redefined_item_incomplete(self):
        source = (
            BOILERPLATE_HEADER
            + "       01 WS-AREA     PIC X(8) VALUE 'PGMA'.\n"
            + "       01 WS-ALT REDEFINES WS-AREA.\n"
            + "          05 WS-ALT-1 PIC X(4).\n"
            + "          05 WS-ALT-2 PIC X(4).\n"
            + BOILERPLATE_PROC
            + "           MOVE 'ZZZZ' TO WS-ALT-2\n"
            + "           CALL WS-AREA\n"
            + "           STOP RUN.\n"
        )
        call = self._calls(source)["WS-AREA"]
        assert call.possible_values == ["PGMA"]
        assert call.get_metadata("possible_values_incomplete") is True

    def test_unrelated_redefines_leaves_the_call_complete(self):
        source = (
            BOILERPLATE_HEADER
            + "       01 WS-PROG     PIC X(8) VALUE 'PGMA'.\n"
            + "       01 WS-AREA     PIC X(8).\n"
            + "       01 WS-ALT REDEFINES WS-AREA PIC X(8).\n"
            + BOILERPLATE_PROC
            + "           MOVE 'ZZZZ' TO WS-ALT\n"
            + "           CALL WS-PROG\n"
            + "           STOP RUN.\n"
        )
        call = self._calls(source)["WS-PROG"]
        assert call.possible_values == ["PGMA"]
        assert not call.get_metadata("possible_values_incomplete")


class TestConditionSetAndMoveSources:
    """Regression for #511: ``SET cond TO TRUE`` writes the CALL variable,
    and an untracked write to a MOVE *source* reaches the CALL as well."""

    @staticmethod
    def _resolve(working_storage: str, procedure: str, name: str = "WS-PGM"):
        ast = parse(
            BOILERPLATE_HEADER + working_storage + BOILERPLATE_PROC + procedure,
            recovery=FAIL_FAST,
        ).ast
        analyzer = DynamicCallAnalyzer()
        analyzer.analyze(ast)
        return analyzer.resolve_variable(name)

    def test_set_condition_to_true_adds_its_value(self):
        ws = (
            "       01 WS-PGM PIC X(8) VALUE 'PGMB'.\n"
            "          88 USE-PGMA VALUE 'PGMA'.\n"
        )
        proc = "           SET USE-PGMA TO TRUE\n           CALL WS-PGM\n           GOBACK.\n"
        assert self._resolve(ws, proc) == (["PGMA", "PGMB"], False)

    def test_set_to_true_moves_the_first_literal(self):
        ws = (
            "       01 WS-PGM PIC X(8).\n"
            "          88 USE-ANY VALUE 'PGMA' 'PGMB'.\n"
            "          88 USE-RNG VALUE 'PGMC' THRU 'PGMD'.\n"
        )
        proc = (
            "           SET USE-ANY TO TRUE\n"
            "           SET USE-RNG TO TRUE\n"
            "           CALL WS-PGM\n"
            "           GOBACK.\n"
        )
        assert self._resolve(ws, proc) == (["PGMA", "PGMC"], False)

    def test_set_to_false(self):
        ws = (
            "       01 WS-PGM PIC X(8).\n"
            "          88 USE-PGMA VALUE 'PGMA' WHEN SET TO FALSE 'PGMF'.\n"
        )
        proc = "           SET USE-PGMA TO FALSE\n           CALL WS-PGM\n           GOBACK.\n"
        assert self._resolve(ws, proc) == (["PGMF"], False)

        ws = "       01 WS-PGM PIC X(8).\n          88 USE-PGMA VALUE 'PGMA'.\n"
        assert self._resolve(ws, proc) == ([], True)

    def test_set_condition_on_an_overlapping_item_is_incomplete(self):
        ws = (
            "       01 WS-CTL.\n"
            "          88 CTL-RESET VALUE 'PGMAPGMB'.\n"
            "          05 WS-PGM PIC X(4) VALUE 'PGMC'.\n"
            "          05 WS-OTHER PIC X(4).\n"
        )
        proc = "           SET CTL-RESET TO TRUE\n           CALL WS-PGM\n           GOBACK.\n"
        assert self._resolve(ws, proc) == (["PGMC"], True)

    def test_condition_name_declared_twice_is_incomplete(self):
        ws = (
            "       01 WS-PGM PIC X(8).\n"
            "          88 USE-IT VALUE 'PGMA'.\n"
            "       01 WS-OTHER PIC X(8).\n"
            "          88 USE-IT VALUE 'PGMZ'.\n"
        )
        proc = "           SET USE-IT TO TRUE\n           CALL WS-PGM\n           GOBACK.\n"
        assert self._resolve(ws, proc) == ([], True)

    def test_accepted_move_source_is_incomplete(self):
        ws = (
            "       01 WS-DEFAULT PIC X(8) VALUE 'PGMC'.\n"
            "       01 WS-MID PIC X(8).\n"
            "       01 WS-PGM PIC X(8).\n"
        )
        proc = (
            "           ACCEPT WS-DEFAULT FROM SYSIN\n"
            "           MOVE WS-DEFAULT TO WS-MID\n"
            "           MOVE WS-MID TO WS-PGM\n"
            "           CALL WS-PGM\n"
            "           GOBACK.\n"
        )
        assert self._resolve(ws, proc) == (["PGMC"], True)

    def test_untracked_move_to_a_source_group_is_incomplete(self):
        ws = (
            "       01 WS-IN PIC X(8).\n"
            "       01 WS-PGM PIC X(8).\n"
            "       01 WS-CTL.\n"
            "          05 WS-CTL-PGM PIC X(8) VALUE 'PGMD'.\n"
        )
        proc = (
            "           MOVE WS-IN TO WS-CTL\n"
            "           MOVE WS-CTL-PGM TO WS-PGM\n"
            "           CALL WS-PGM\n"
            "           GOBACK.\n"
        )
        assert self._resolve(ws, proc) == (["PGMD"], True)

    def test_literal_move_to_a_source_group_adds_its_slice(self):
        ws = (
            "       01 WS-PGM PIC X(8).\n"
            "       01 WS-CTL.\n"
            "          05 WS-CTL-HDR PIC X(2).\n"
            "          05 WS-CTL-PGM PIC X(8) VALUE 'PGMD'.\n"
        )
        proc = (
            "           MOVE 'XXPGMX' TO WS-CTL\n"
            "           MOVE WS-CTL-PGM TO WS-PGM\n"
            "           CALL WS-PGM\n"
            "           GOBACK.\n"
        )
        assert self._resolve(ws, proc) == (["PGMD", "PGMX"], False)

    def test_literal_move_to_a_table_group_is_incomplete(self):
        ws = (
            "       01 WS-PGM PIC X(8).\n"
            "       01 WS-CTL.\n"
            "          05 WS-ENT OCCURS 2 TIMES.\n"
            "             10 WS-CTL-PGM PIC X(8).\n"
        )
        proc = (
            "           MOVE 'PGMX' TO WS-CTL\n"
            "           MOVE WS-CTL-PGM (1) TO WS-PGM\n"
            "           CALL WS-PGM\n"
            "           GOBACK.\n"
        )
        values, incomplete = self._resolve(ws, proc)
        assert incomplete is True
        assert "PGMX" not in values

    def test_issue_repro_two(self):
        ws = (
            "       01 WS-DEFAULT PIC X(8) VALUE 'PGMC'.\n"
            "       01 WS-PGM PIC X(8).\n"
            "       01 WS-CTL.\n"
            "          05 WS-CTL-PGM PIC X(8) VALUE 'PGMD'.\n"
        )
        proc = (
            "           ACCEPT WS-DEFAULT FROM SYSIN\n"
            "           MOVE WS-DEFAULT TO WS-PGM\n"
            "           CALL WS-PGM\n"
            "           MOVE 'PGMX' TO WS-CTL\n"
            "           MOVE WS-CTL-PGM TO WS-PGM\n"
            "           CALL WS-PGM\n"
            "           GOBACK.\n"
        )
        assert self._resolve(ws, proc) == (["PGMC", "PGMD", "PGMX"], True)


def _parse(source: str):
    result = parse(source, recovery=FAIL_FAST)
    assert not result.errors, result.errors
    return result.ast


def _program(procedure: str, working_storage: str = "", head: str = "") -> str:
    return (
        "       IDENTIFICATION DIVISION.\n"
        "       PROGRAM-ID. T1.\n"
        f"{head}"
        "       DATA DIVISION.\n"
        "       WORKING-STORAGE SECTION.\n"
        f"{working_storage}"
        "       PROCEDURE DIVISION.\n"
        f"{procedure}"
    )


# ---------------------------------------------------------------------------
# DynamicCallAnalyzer
# ---------------------------------------------------------------------------


def _dynamic_call(statement: str, working_storage: str | None = None):
    ws = working_storage or (
        "       01 WS-PROG PIC X(8) VALUE 'PROGA'.\n       01 WS-IN PIC X(8).\n"
    )
    ast = _parse(
        _program(
            f"       P1.\n{statement}           CALL WS-PROG\n           STOP RUN.\n",
            ws,
        )
    )
    DynamicCallAnalyzer().analyze(ast)
    return next(c for c in ast.find_all_by_type("CallStatement") if c.is_dynamic)


def test_dynamic_call_values_incomplete_after_accept_string_initialize():
    for statement in (
        "           ACCEPT WS-PROG\n",
        "           STRING 'PR' 'OGB' DELIMITED BY SIZE INTO WS-PROG\n",
        "           UNSTRING WS-IN DELIMITED BY ' ' INTO WS-PROG\n",
        "           INITIALIZE WS-PROG\n",
        "           INSPECT WS-PROG REPLACING ALL 'A' BY 'B'\n",
        "           CALL 'GETNAME' USING WS-PROG\n",
    ):
        call = _dynamic_call(statement)
        assert call.possible_values == ["PROGA"], statement
        assert call.get_metadata("possible_values_incomplete") is True, statement


def test_dynamic_call_values_incomplete_after_group_or_partial_move():
    group_ws = (
        "       01 WS-GRP.\n          05 WS-PROG PIC X(8) VALUE 'PROGA'.\n"
        "       01 WS-IN PIC X(8).\n"
    )
    call = _dynamic_call("           MOVE WS-IN TO WS-GRP\n", group_ws)
    assert call.get_metadata("possible_values_incomplete") is True
    # A literal MOVE to the group gives WS-PROG its slice of the literal,
    # an exact value (#511).
    call = _dynamic_call("           MOVE 'PROGB' TO WS-GRP\n", group_ws)
    assert call.possible_values == ["PROGA", "PROGB"]
    assert call.get_metadata("possible_values_incomplete") is None

    call = _dynamic_call("           MOVE SPACES TO WS-PROG(1:4)\n")
    # A reference-modified MOVE is not the item's whole value.
    assert call.possible_values == ["PROGA"]
    assert call.get_metadata("possible_values_incomplete") is True


def test_dynamic_call_values_complete_for_plain_and_qualified_moves():
    call = _dynamic_call("           MOVE 'PROGB' TO WS-PROG\n")
    assert call.possible_values == ["PROGA", "PROGB"]
    assert not call.get_metadata("possible_values_incomplete")

    group_ws = "       01 WS-GRP.\n          05 WS-PROG PIC X(8) VALUE 'PROGA'.\n"
    call = _dynamic_call("           MOVE 'PROGB' TO WS-PROG OF WS-GRP\n", group_ws)
    assert call.possible_values == ["PROGA", "PROGB"]
    assert not call.get_metadata("possible_values_incomplete")


def _ast(source: str):
    result = parse(source, recovery=FAIL_FAST)
    assert result.ast is not None, result.errors
    return result.ast


# ---------------------------------------------------------------------------
# DynamicCallAnalyzer: each program unit on its own names
# ---------------------------------------------------------------------------

NESTED = """       IDENTIFICATION DIVISION.
       PROGRAM-ID. OUTER.
       DATA DIVISION.
       WORKING-STORAGE SECTION.
       01 WS-PGM PIC X(8) VALUE 'OUTPGM'.
       01 WS-G PIC X(8) GLOBAL VALUE 'GPGM'.
       PROCEDURE DIVISION.
           CALL WS-PGM
           GOBACK.
       IDENTIFICATION DIVISION.
       PROGRAM-ID. INNER.
       DATA DIVISION.
       WORKING-STORAGE SECTION.
       01 WS-PGM PIC X(8) VALUE 'INPGM'.
       PROCEDURE DIVISION.
           CALL WS-PGM
           CALL WS-G
           GOBACK.
       END PROGRAM INNER.
       END PROGRAM OUTER.
"""


def _calls(unit):
    return [
        s
        for s in unit.get_all_statements()
        if s.statement_type == "CALL" and s not in _inner_calls(unit)
    ]


def _inner_calls(unit):
    return [
        s
        for inner in unit.contained_programs
        for s in inner.get_all_statements()
        if s.statement_type == "CALL"
    ]


def test_dynamic_call_values_do_not_cross_program_units():
    ast = _ast(NESTED)
    DynamicCallAnalyzer().analyze(ast)
    (outer_call,) = _calls(ast)
    inner_pgm, inner_global = _inner_calls(ast)
    assert outer_call.possible_values == ["OUTPGM"]
    assert not outer_call.get_metadata("possible_values_incomplete")
    assert inner_pgm.possible_values == ["INPGM"]
    assert not inner_pgm.get_metadata("possible_values_incomplete")
    # A container's GLOBAL item: not tracked in the inner unit, so not exact.
    assert inner_global.possible_values == []
    assert inner_global.get_metadata("possible_values_incomplete") is True


def test_reanalysing_a_unit_clears_stale_values_and_flag():
    ast = _ast(NESTED)
    inner = ast.contained_programs[0]
    inner_pgm = _inner_calls(ast)[0]
    inner_pgm.set_possible_values(["STALE"])
    inner_pgm.set_metadata("possible_values_incomplete", True)
    DynamicCallAnalyzer().analyze(inner)
    assert inner_pgm.possible_values == ["INPGM"]
    assert not inner_pgm.has_metadata("possible_values_incomplete")
    # Outer, then inner (codebase.py's order) agrees with a single outer pass.
    DynamicCallAnalyzer().analyze(ast)
    DynamicCallAnalyzer().analyze(inner)
    assert inner_pgm.possible_values == ["INPGM"]


def test_contained_unit_analysed_alone_still_flags_a_container_global():
    ast = _ast(NESTED)
    inner = ast.contained_programs[0]
    DynamicCallAnalyzer().analyze(inner)
    inner_global = _inner_calls(ast)[1]
    assert inner_global.possible_values == []
    assert inner_global.get_metadata("possible_values_incomplete") is True


# Regression tests for #564: DynamicCallAnalyzer reported a dynamic CALL's
# ``possible_values`` as complete when the CALL variable's storage is also
# filled by something other than this program's MOVEs (the caller, a READ or
# RETURN, EXEC SQL, EXEC CICS), and copied MOVE sources in source order rather
# than execution order.


def _calls_2(source: str) -> dict:
    result = parse(source, recovery=FAIL_FAST)
    assert result.errors == []
    DynamicCallAnalyzer().analyze(result.ast)
    return {
        call.called_program: call
        for call in result.ast.find_all_by_type("CallStatement")
        if call.is_dynamic
    }


def _incomplete(call) -> bool:
    return call.get_metadata("possible_values_incomplete") is True


def _program_2(data: str, procedure: str, using: str = "") -> str:
    return program(
        program_id="DC564",
        environment=(
            "       INPUT-OUTPUT SECTION.\n"
            "       FILE-CONTROL.\n"
            "           SELECT CTL-FILE ASSIGN TO CTLDD.\n"
            "           SELECT OUT-FILE ASSIGN TO OUTDD.\n"
            "           SELECT SRT-FILE ASSIGN TO SRTWK.\n"
        ),
        file_section=(
            "       FD CTL-FILE.\n"
            "       01 CTL-REC.\n"
            "          05 CTL-PGM PIC X(8).\n"
            "       FD OUT-FILE.\n"
            "       01 OUT-REC.\n"
            "          05 OUT-PGM PIC X(8).\n"
            "       SD SRT-FILE.\n"
            "       01 SRT-REC.\n"
            "          05 SRT-PGM PIC X(8).\n"
        ),
        working_storage="       01 WS-IN PIC X(8).\n" + data,
        using=using,
        procedure="       MAIN-PARA.\n" + procedure + "           GOBACK.\n",
    )


class TestExecutionOrderPropagationIssue564:
    """Repro 1: a MOVE that runs earlier but sits later in the source."""

    SOURCE = """\
       IDENTIFICATION DIVISION.
       PROGRAM-ID. DC1.
       DATA DIVISION.
       WORKING-STORAGE SECTION.
       01 WS-DEFAULT PIC X(8) VALUE 'PGMA'.
       01 WS-PGM     PIC X(8).
       PROCEDURE DIVISION.
       MAIN-PARA.
           PERFORM SET-DEFAULT
           PERFORM DO-CALL
           GOBACK.
       DO-CALL.
           MOVE WS-DEFAULT TO WS-PGM
           CALL WS-PGM.
       SET-DEFAULT.
           MOVE 'PGMB' TO WS-DEFAULT.
"""

    def test_later_source_move_reaches_the_call(self):
        call = _calls_2(self.SOURCE)["WS-PGM"]
        assert call.possible_values == ["PGMA", "PGMB"]
        assert not _incomplete(call)

    def test_chain_of_moves_in_reverse_source_order(self):
        source = _program_2(
            "       01 WS-A PIC X(8).\n"
            "       01 WS-B PIC X(8).\n"
            "       01 WS-C PIC X(8).\n",
            "           MOVE WS-B TO WS-C\n"
            "           MOVE WS-A TO WS-B\n"
            "           MOVE 'PGMZ' TO WS-A\n"
            "           CALL WS-C\n",
        )
        call = _calls_2(source)["WS-C"]
        assert "PGMZ" in call.possible_values

    def test_untracked_source_seen_later_still_marks_incomplete(self):
        source = _program_2(
            "       01 WS-A PIC X(8) VALUE 'PGMA'.\n       01 WS-B PIC X(8).\n",
            "           MOVE WS-A TO WS-B\n"
            "           CALL WS-B\n"
            "           MOVE WS-IN TO WS-A\n",
        )
        assert _incomplete(_calls_2(source)["WS-B"])


class TestExternallySuppliedStorageIssue564:
    """Repro 2: storage written by READ, by the caller, by SQL or by CICS."""

    def test_field_of_a_read_files_record(self):
        source = _program_2(
            "",
            "           OPEN INPUT CTL-FILE\n"
            "           READ CTL-FILE\n"
            "           IF CTL-PGM = SPACES MOVE 'PGMA' TO CTL-PGM END-IF\n"
            "           CALL CTL-PGM\n",
        )
        call = _calls_2(source)["CTL-PGM"]
        assert call.possible_values == ["PGMA"]
        assert _incomplete(call)

    def test_read_into_also_fills_the_record_area(self):
        source = _program_2(
            "",
            "           READ CTL-FILE INTO WS-IN\n"
            "           MOVE 'PGMA' TO CTL-PGM\n"
            "           CALL CTL-PGM\n",
        )
        assert _incomplete(_calls_2(source)["CTL-PGM"])

    def test_field_of_a_returned_sort_record(self):
        source = _program_2(
            "",
            "           RETURN SRT-FILE AT END CONTINUE END-RETURN\n"
            "           MOVE 'PGMA' TO SRT-PGM\n"
            "           CALL SRT-PGM\n",
        )
        assert _incomplete(_calls_2(source)["SRT-PGM"])

    def test_record_of_a_file_never_read_stays_complete(self):
        source = _program_2(
            "",
            "           READ CTL-FILE\n"
            "           MOVE 'PGMA' TO OUT-PGM\n"
            "           CALL OUT-PGM\n",
        )
        call = _calls_2(source)["OUT-PGM"]
        assert call.possible_values == ["PGMA"]
        assert not _incomplete(call)

    def test_linkage_parameter(self):
        source = _program_2(
            "       LINKAGE SECTION.\n       01 LK-PGM PIC X(8).\n",
            "           IF LK-PGM = SPACES MOVE 'PGMB' TO LK-PGM END-IF\n"
            "           CALL LK-PGM\n",
            using="LK-PGM",
        )
        call = _calls_2(source)["LK-PGM"]
        assert call.possible_values == ["PGMB"]
        assert _incomplete(call)

    def test_linkage_subordinate_item(self):
        source = _program_2(
            "       LINKAGE SECTION.\n"
            "       01 LK-AREA.\n"
            "          05 LK-PGM PIC X(8).\n",
            "           MOVE 'PGMB' TO LK-PGM\n           CALL LK-PGM\n",
            using="LK-AREA",
        )
        assert _incomplete(_calls_2(source)["LK-PGM"])

    def test_move_out_of_a_linkage_item_carries_the_flag(self):
        source = _program_2(
            "       01 WS-PGM PIC X(8).\n"
            "       LINKAGE SECTION.\n"
            "       01 LK-PGM PIC X(8).\n",
            "           MOVE 'PGMB' TO LK-PGM\n"
            "           MOVE LK-PGM TO WS-PGM\n"
            "           CALL WS-PGM\n",
            using="LK-PGM",
        )
        call = _calls_2(source)["WS-PGM"]
        assert call.possible_values == ["PGMB"]
        assert _incomplete(call)

    def test_sql_select_into_host_variable(self):
        source = _program_2(
            "       01 WS-P1 PIC X(8) VALUE 'PGMA'.\n",
            "           EXEC SQL SELECT PGM INTO :WS-P1 FROM T END-EXEC\n"
            "           CALL WS-P1\n",
        )
        call = _calls_2(source)["WS-P1"]
        assert call.possible_values == ["PGMA"]
        assert _incomplete(call)

    def test_sql_fetch_into_group_host_variable(self):
        source = _program_2(
            "       01 WS-ROW.\n          05 WS-P1 PIC X(8) VALUE 'PGMA'.\n",
            "           EXEC SQL FETCH C1 INTO :WS-ROW END-EXEC\n"
            "           CALL WS-P1\n",
        )
        assert _incomplete(_calls_2(source)["WS-P1"])

    def test_sql_set_host_variable(self):
        source = _program_2(
            "       01 WS-P1 PIC X(8) VALUE 'PGMA'.\n",
            "           EXEC SQL SET :WS-P1 = CURRENT SERVER END-EXEC\n"
            "           CALL WS-P1\n",
        )
        assert _incomplete(_calls_2(source)["WS-P1"])

    def test_sql_where_input_host_variable_stays_complete(self):
        source = _program_2(
            "       01 WS-P1 PIC X(8) VALUE 'PGMA'.\n       01 WS-N  PIC X(8).\n",
            "           EXEC SQL SELECT N INTO :WS-N FROM T WHERE P = :WS-P1\n"
            "           END-EXEC\n"
            "           CALL WS-P1\n",
        )
        call = _calls_2(source)["WS-P1"]
        assert call.possible_values == ["PGMA"]
        assert not _incomplete(call)

    def test_cics_retrieve_into(self):
        source = _program_2(
            "       01 WS-P2 PIC X(8) VALUE 'PGMA'.\n",
            "           EXEC CICS RETRIEVE INTO(WS-P2) END-EXEC\n"
            "           CALL WS-P2\n",
        )
        call = _calls_2(source)["WS-P2"]
        assert call.possible_values == ["PGMA"]
        assert _incomplete(call)

    def test_cics_assign_option(self):
        source = _program_2(
            "       01 WS-P3 PIC X(8) VALUE 'PGMA'.\n",
            "           EXEC CICS ASSIGN USERID(WS-P3) END-EXEC\n"
            "           CALL WS-P3\n",
        )
        assert _incomplete(_calls_2(source)["WS-P3"])

    def test_cics_input_option_stays_complete(self):
        source = _program_2(
            "       01 WS-P4 PIC X(8) VALUE 'PGMA'.\n",
            "           EXEC CICS LINK PROGRAM(WS-P4) END-EXEC\n"
            "           CALL WS-P4\n",
        )
        assert not _incomplete(_calls_2(source)["WS-P4"])

    def test_plain_working_storage_call_stays_complete(self):
        source = _program_2(
            "       01 WS-OK PIC X(8) VALUE 'PGMA'.\n",
            "           CALL WS-OK\n",
        )
        call = _calls_2(source)["WS-OK"]
        assert call.possible_values == ["PGMA"]
        assert not _incomplete(call)


def _program_3(procedure: str, name: str = "MAINP") -> str:
    return program(
        program_id=name,
        working_storage=(
            "       01 WS-PP USAGE PROCEDURE-POINTER.\n"
            "       01 WS-FP USAGE FUNCTION-POINTER.\n"
            "       01 WS-P2 USAGE PROCEDURE-POINTER.\n"
            "       01 WS-NM PIC X(8) VALUE 'OTHERP'.\n"
            "       01 WS-IN PIC X(8).\n"
        ),
        procedure=procedure + "           GOBACK.\n",
    )


def _calls_3(source: str) -> dict:
    result = parse(source, recovery=FAIL_FAST)
    assert result.errors == []
    DynamicCallAnalyzer().analyze(result.ast)
    calls: dict = {}
    for call in result.ast.find_all_by_type("CallStatement"):
        calls.setdefault(call.called_program, call)
    return calls


def test_set_to_entry_literal_resolves_the_call_issue_593() -> None:
    calls = _calls_3(
        _program_3(
            "           SET WS-PP TO ENTRY 'SUBPGM'\n"
            "           CALL WS-PP\n"
            "           SET WS-FP TO ENTRY 'SUBFN'\n"
            "           CALL WS-FP\n"
        )
    )
    assert calls["WS-PP"].possible_values == ["SUBPGM"]
    assert not _incomplete(calls["WS-PP"])
    assert calls["WS-FP"].possible_values == ["SUBFN"]
    assert not _incomplete(calls["WS-FP"])


def test_set_pointer_to_pointer_copies_the_value_set_issue_593() -> None:
    calls = _calls_3(
        _program_3(
            "           SET WS-PP TO ENTRY 'SUBPGM'\n"
            "           SET WS-P2 TO WS-PP\n"
            "           CALL WS-P2\n"
        )
    )
    assert calls["WS-P2"].possible_values == ["SUBPGM"]
    assert not _incomplete(calls["WS-P2"])


def test_set_to_entry_identifier_reads_the_identifier_issue_593() -> None:
    calls = _calls_3(
        _program_3("           SET WS-PP TO ENTRY WS-NM\n           CALL WS-PP\n")
    )
    assert calls["WS-PP"].possible_values == ["OTHERP"]
    assert not _incomplete(calls["WS-PP"])


def test_set_to_entry_unknown_identifier_is_incomplete_issue_593() -> None:
    calls = _calls_3(
        _program_3(
            "           ACCEPT WS-IN\n"
            "           SET WS-PP TO ENTRY WS-IN\n"
            "           CALL WS-PP\n"
        )
    )
    assert _incomplete(calls["WS-PP"])


def test_unresolvable_set_keeps_the_incomplete_flag_issue_593() -> None:
    calls = _calls_3(
        _program_3(
            "           SET WS-PP TO ENTRY 'SUBPGM'\n"
            "           SET WS-PP TO ADDRESS OF WS-NM\n"
            "           CALL WS-PP\n"
        )
    )
    assert calls["WS-PP"].possible_values == ["SUBPGM"]
    assert _incomplete(calls["WS-PP"])


def test_set_to_null_adds_no_target_issue_593() -> None:
    calls = _calls_3(
        _program_3(
            "           SET WS-PP TO ENTRY 'SUBPGM'\n"
            "           SET WS-PP TO NULL\n"
            "           CALL WS-PP\n"
        )
    )
    assert calls["WS-PP"].possible_values == ["SUBPGM"]
    assert not _incomplete(calls["WS-PP"])


# Issue #185: a group's VALUE-built starting image is one of its values.
#
# ``01 WS-GRP. 05 WS-P1 PIC X(4) VALUE 'PGMC'. 05 WS-P2 PIC X(4) VALUE SPACES.``
# starts out holding ``'PGMC    '``. A literal MOVE to the group elsewhere adds a
# value; it must not replace that starting image, or a ``MOVE WS-GRP TO WS-PGM``
# run before the literal MOVE reaches a program the report leaves out, flagged
# complete. The pass is a fixpoint over source order, so swapping the
# paragraphs must not change the result.

P1_WRITE = "       P1.\n           MOVE {literal} TO WS-GRP.\n"

P2_CALL = "       P2.\n           MOVE WS-GRP TO WS-PGM.\n           CALL WS-PGM.\n"


def _program_4(group: str, literal: str, p1_first: bool) -> str:
    p1 = P1_WRITE.format(literal=literal)
    body = p1 + P2_CALL if p1_first else P2_CALL + p1
    return program(
        program_id="P",
        working_storage="       01 WS-PGM PIC X(8) VALUE 'PGMA'.\n" + group,
        procedure="       MAIN-PARA.\n"
        "           PERFORM P2.\n"
        "           PERFORM P1.\n"
        "           GOBACK.\n" + body,
    )


def _call(source: str) -> dict[str, Any]:
    result = parse(source, recovery=FAIL_FAST)
    assert result.ast is not None, result.errors
    DynamicCallAnalyzer().analyze(result.ast)
    (call,) = result.ast.find_all_by_type("CallStatement")
    return {
        "possible_values": sorted(call.possible_values or []),
        "possible_values_incomplete": bool(
            call.get_metadata("possible_values_incomplete")
        ),
        "site_values": sorted(call.get_metadata("site_values") or []),
        "site_values_incomplete": bool(call.get_metadata("site_values_incomplete")),
    }


FULL = (
    "       01 WS-GRP.\n"
    "          05 WS-P1 PIC X(4) VALUE 'PGMC'.\n"
    "          05 WS-P2 PIC X(4) VALUE SPACES.\n"
)

PARTIAL = (
    "       01 WS-GRP.\n"
    "          05 WS-P1 PIC X(4) VALUE 'PGMC'.\n"
    "          05 WS-P2 PIC X(4).\n"
)


@pytest.mark.parametrize("literal", ["'PGMD'", "SPACES"])
@pytest.mark.parametrize("p1_first", [False, True], ids=["write-after", "write-first"])
def test_group_starting_image_is_kept_issue_185(literal: str, p1_first: bool) -> None:
    call = _call(_program_4(FULL, literal, p1_first))
    assert "PGMC" in call["possible_values"]
    assert "PGMC" in call["site_values"]
    assert not call["possible_values_incomplete"]
    assert not call["site_values_incomplete"]


@pytest.mark.parametrize("group", [FULL, PARTIAL], ids=["full", "partial"])
@pytest.mark.parametrize("literal", ["'PGMD'", "SPACES"])
def test_source_order_does_not_change_the_result_issue_185(
    group: str, literal: str
) -> None:
    assert _call(_program_4(group, literal, p1_first=False)) == _call(
        _program_4(group, literal, p1_first=True)
    )


@pytest.mark.parametrize("p1_first", [False, True], ids=["write-after", "write-first"])
def test_group_with_bytes_no_value_fixes_is_incomplete_issue_185(
    p1_first: bool,
) -> None:
    call = _call(_program_4(PARTIAL, "'PGMD'", p1_first))
    assert call["possible_values_incomplete"]
    assert call["site_values_incomplete"]


def test_occurs_under_the_group_is_incomplete_issue_185() -> None:
    group = (
        "       01 WS-GRP.\n          05 WS-P1 PIC X(4) VALUE 'PGMC' OCCURS 2 TIMES.\n"
    )
    call = _call(_program_4(group, "'PGMD'", p1_first=False))
    assert call["possible_values_incomplete"]


_TEMPLATE = """\
       IDENTIFICATION DIVISION.
       PROGRAM-ID. DYNTRK.
       DATA DIVISION.
       WORKING-STORAGE SECTION.
       01 WS-PGM PIC X(8){value}.
       PROCEDURE DIVISION.
       MAIN-PARA.
           CALL WS-PGM
           STOP RUN.
"""


def _parse_2(value: str = ""):
    result = parse(
        _TEMPLATE.format(value=value), recovery=FAIL_FAST, filename="dyntrk.cbl"
    )
    assert result.ast is not None, result.errors
    return result.ast


def _call_2(ast) -> CallStatement:
    call = ast.find_statements("CALL")[0]
    assert isinstance(call, CallStatement) and call.is_dynamic
    return call


class TestPossibleValuesTrackedIssue46:
    def test_new_statement_is_untracked(self) -> None:
        call = CallStatement(SourceLocation(line=1, column=1))
        assert call.possible_values == []
        assert call.possible_values_tracked is False

    def test_parsed_call_is_untracked_until_analyzed(self) -> None:
        call = _call_2(_parse_2())
        assert call.possible_values == []
        assert call.possible_values_tracked is False

    def test_tracked_with_no_values(self) -> None:
        ast = _parse_2()
        DynamicCallAnalyzer().analyze(ast)
        call = _call_2(ast)
        assert call.possible_values == []
        assert call.possible_values_tracked is True

    def test_tracked_with_values(self) -> None:
        ast = _parse_2(' VALUE "PROGA"')
        DynamicCallAnalyzer().analyze(ast)
        call = _call_2(ast)
        assert call.possible_values == ["PROGA"]
        assert call.possible_values_tracked is True

    def test_set_possible_values_marks_tracked_even_when_empty(self) -> None:
        call = CallStatement(SourceLocation(line=1, column=1))
        call.set_possible_values([])
        assert call.possible_values_tracked is True

    def test_to_dict_carries_the_flag(self) -> None:
        ast = _parse_2()
        assert _call_2(ast).to_dict()["possible_values_tracked"] is False
        DynamicCallAnalyzer().analyze(ast)
        data = _call_2(ast).to_dict()
        assert data["possible_values"] == []
        assert data["possible_values_tracked"] is True


# Issue #49: ``_extract_literal_value`` reads literals only.
#
# Its trailing fallback returned any identifier-shaped text as if it were a
# value. MOVE / SET / site-value callers gate on ``_is_definite_literal``
# first, but a VALUE clause is read without that gate, so ``VALUE QUOTES``
# became the made-up program name ``"QUOTES"`` -- while ``MOVE QUOTES TO`` the
# same item marked it incomplete. A VALUE the reader does not understand is
# unknown, not a candidate.

_TEMPLATE_2 = """\
       IDENTIFICATION DIVISION.
       PROGRAM-ID. LITFB.
       DATA DIVISION.
       WORKING-STORAGE SECTION.
       01 WS-PGM PIC X(8){value}.
       PROCEDURE DIVISION.
       MAIN-PARA.
{body}           CALL WS-PGM
           STOP RUN.
"""


def _call_3(value: str = "", body: str = ""):
    result = parse(
        _TEMPLATE_2.format(value=value, body=body), recovery=FAIL_FAST, filename="l.cbl"
    )
    assert result.ast is not None, result.errors
    DynamicCallAnalyzer().analyze(result.ast)
    return result.ast.find_statements("CALL")[0]


@pytest.mark.parametrize("value", [" VALUE QUOTES", " VALUE QUOTE"])
def test_unread_figurative_value_is_unknown_not_a_candidate_issue_49(
    value: str,
) -> None:
    call = _call_3(value)
    assert call.possible_values == []
    assert call.get_metadata("possible_values_incomplete") is True


def test_value_and_move_of_the_same_constant_agree_issue_49() -> None:
    by_value = _call_3(" VALUE QUOTES")
    by_move = _call_3(body="           MOVE QUOTES TO WS-PGM\n")
    assert by_value.possible_values == by_move.possible_values == []
    assert by_value.get_metadata("possible_values_incomplete") is True
    assert by_move.get_metadata("possible_values_incomplete") is True


@pytest.mark.parametrize(
    ("literal", "expected"),
    [
        ('"PROGRAM-A"', "PROGRAM-A"),
        ("'PROGRAM-B'", "PROGRAM-B"),
        ("123", "123"),
        ("ZERO", "0"),
        ("ZEROES", "0"),
        ("SPACES", " "),
        ("LOW-VALUE", "\x00"),
        ("HIGH-VALUES", "\xff"),
    ],
)
class TestLiteralsStillReadIssue49:
    def test_value_clause(self, literal: str, expected: str) -> None:
        call = _call_3(f" VALUE {literal}")
        assert call.possible_values == [expected]
        assert not call.get_metadata("possible_values_incomplete")

    def test_move_source(self, literal: str, expected: str) -> None:
        call = _call_3(body=f"           MOVE {literal} TO WS-PGM\n")
        assert call.possible_values == [expected]
        assert not call.get_metadata("possible_values_incomplete")


def test_condition_value_without_quotes_is_still_its_value_issue_49() -> None:
    # An 88's values come without quotes; SET cond TO TRUE still writes it.
    source = """\
       IDENTIFICATION DIVISION.
       PROGRAM-ID. LITFB88.
       DATA DIVISION.
       WORKING-STORAGE SECTION.
       01 WS-PGM PIC X(8).
          88 PGM-C VALUE 'PROGC'.
       PROCEDURE DIVISION.
       MAIN-PARA.
           SET PGM-C TO TRUE
           CALL WS-PGM
           STOP RUN.
"""
    result = parse(source, recovery=FAIL_FAST, filename="l88.cbl")
    assert result.ast is not None, result.errors
    DynamicCallAnalyzer().analyze(result.ast)
    assert result.ast.find_statements("CALL")[0].possible_values == ["PROGC"]


def _ast_2(source: str, filename: str = "audit.cbl"):
    result = parse(source, recovery=FAIL_FAST, filename=filename)
    assert result.ast is not None, result.errors
    return result.ast


class TestB3UntrackedIdentifierSourceIsNotAValue:
    """A-B3: `MOVE WS-INPUT-PROG TO WS-TARGET` with an untracked source must
    not record the NAME "WS-INPUT-PROG" as a possible CALL value."""

    SOURCE = """\
       IDENTIFICATION DIVISION.
       PROGRAM-ID. UNTRACKED.
       DATA DIVISION.
       WORKING-STORAGE SECTION.
       01 WS-INPUT-PROG PIC X(8).
       01 WS-TARGET PIC X(8).
       PROCEDURE DIVISION.
       MAIN-PARA.
           MOVE WS-INPUT-PROG TO WS-TARGET
           CALL WS-TARGET
           STOP RUN.
"""

    def _dynamic_call(self, ast):
        return next(c for c in ast.find_statements("CALL") if c.is_dynamic)

    def test_source_name_is_not_recorded_as_a_value(self):
        ast = _ast_2(self.SOURCE)
        analyzer = DynamicCallAnalyzer()
        analyzer.analyze(ast)
        assert analyzer.get_variable_values("WS-TARGET") == []
        assert self._dynamic_call(ast).possible_values == []

    def test_target_value_set_is_flagged_incomplete(self):
        ast = _ast_2(self.SOURCE)
        DynamicCallAnalyzer().analyze(ast)
        call = self._dynamic_call(ast)
        assert call.get_metadata("possible_values_incomplete") is True

    def test_quoted_literal_moves_are_still_tracked_and_complete(self):
        source = """\
       IDENTIFICATION DIVISION.
       PROGRAM-ID. QUOTED.
       DATA DIVISION.
       WORKING-STORAGE SECTION.
       01 WS-TARGET PIC X(8).
       PROCEDURE DIVISION.
       MAIN-PARA.
           MOVE 'SUBPROG' TO WS-TARGET
           CALL WS-TARGET
           STOP RUN.
"""
        ast = _ast_2(source)
        DynamicCallAnalyzer().analyze(ast)
        call = self._dynamic_call(ast)
        assert call.possible_values == ["SUBPROG"]
        assert not call.get_metadata("possible_values_incomplete")

    def test_incompleteness_propagates_through_variable_moves(self):
        source = """\
       IDENTIFICATION DIVISION.
       PROGRAM-ID. PROPAGATE.
       DATA DIVISION.
       WORKING-STORAGE SECTION.
       01 WS-UNKNOWN PIC X(8).
       01 WS-MID PIC X(8).
       01 WS-TARGET PIC X(8).
       PROCEDURE DIVISION.
       MAIN-PARA.
           MOVE 'REALPROG' TO WS-MID
           MOVE WS-UNKNOWN TO WS-MID
           MOVE WS-MID TO WS-TARGET
           CALL WS-TARGET
           STOP RUN.
"""
        ast = _ast_2(source)
        DynamicCallAnalyzer().analyze(ast)
        call = self._dynamic_call(ast)
        # The known value still propagates, but the set is flagged as not
        # exhaustive because WS-MID also received an unresolvable value.
        assert call.possible_values == ["REALPROG"]
        assert call.get_metadata("possible_values_incomplete") is True


def _parse_3(source: str):
    result = parse(source, recovery=FAIL_FAST)
    assert result.ast is not None
    return result.ast


class TestA2PossibleValuesDeterministic:
    def test_possible_values_are_sorted(self):
        ast = _parse_3("""       IDENTIFICATION DIVISION.
       PROGRAM-ID. DYNSORT.
       DATA DIVISION.
       WORKING-STORAGE SECTION.
       01 WS-PROG PIC X(8).
       PROCEDURE DIVISION.
       MAIN-PARA.
           MOVE 'PROGE' TO WS-PROG.
           MOVE 'PROGB' TO WS-PROG.
           MOVE 'PROGD' TO WS-PROG.
           MOVE 'PROGA' TO WS-PROG.
           MOVE 'PROGC' TO WS-PROG.
           CALL WS-PROG.
           STOP RUN.
""")
        from lucille.cobol.analysis.value_tracker import DynamicCallAnalyzer

        DynamicCallAnalyzer().analyze(ast)
        (call,) = ast.find_all_by_type("CallStatement")
        assert call.possible_values == sorted(call.possible_values)
        assert call.possible_values == [
            "PROGA",
            "PROGB",
            "PROGC",
            "PROGD",
            "PROGE",
        ]
