"""Edge-case regression tests for refactored cobol/analysis helpers (batch A).

Covers branch gaps identified during post-refactor review (#78) across:
- _sql_flow.py (INSERT sub-select / count mismatch, UPDATE alias / row-value SET,
  WITH CTE, FETCH without INTO)
- const_fold.py (_fold_divide_into, _known_write_targets, _fold_write when
  uncertain, _poison_perform_frame, _poison_state_effects, _decide_logical)
- domains.py (_apply_numeric_figurative, _apply_numeric_set, _apply_numeric)
- dclgen_check.py (_DdlIndex.lookup via unqualified alias for qualified table)
- boundary_inventory.py (_into_target_write_names, _after_call_effect)
- compiler_checks.py (_extract_subscript_and_refmod, _comparison_children)
- bug_patterns.py (_walk_statement_value exception and depth-cap guards)
"""

from __future__ import annotations

import logging

from lucille.cobol.analysis._sql_flow import analyze_sql
from lucille.cobol.analysis.boundary_inventory import BoundaryInventoryAnalyzer
from lucille.cobol.analysis.bug_patterns import _statement_strings
from lucille.cobol.analysis.compiler_checks import (
    CompilerCheckAnalyzer,
    CompilerChecks,
    _comparisons,
)
from lucille.cobol.analysis.const_fold import ConstantFolder
from lucille.cobol.analysis.constraints import FieldConstraint
from lucille.cobol.analysis.dclgen_check import DclgenChecker
from lucille.cobol.analysis.domains import Unsatisfiable, Witness, solve
from lucille.cobol.generators import ProgramLayoutIndex
from lucille.cobol.layout.fields import FieldCategory, FieldSpec
from lucille.cobol.layout.program import ResolvedField
from lucille.cobol.models.ast_base import SourceLocation
from lucille.cobol.models.data_items import CobolDataItem
from lucille.cobol.models.statements.base import ConditionalExpression
from lucille.defs import parse_ddl
from tests.cobol._builders import FAIL_FAST, parse


def _free_program(
    working: str = "",
    procedure: str = "GOBACK.",
    *,
    program_id: str = "TESTPGM",
    env: str = "",
    file_section: str = "",
    linkage: str = "",
    using: str = "",
) -> str:
    parts = [
        ">>SOURCE FORMAT FREE",
        "IDENTIFICATION DIVISION.",
        f"PROGRAM-ID. {program_id}.",
    ]
    if env:
        parts.append(env)
    parts.append("DATA DIVISION.")
    if file_section:
        parts.append("FILE SECTION.")
        parts.append(file_section)
    parts.append("WORKING-STORAGE SECTION.")
    if working:
        parts.append(working)
    if linkage:
        parts.append("LINKAGE SECTION.")
        parts.append(linkage)
    proc_header = (
        f"PROCEDURE DIVISION USING {using}." if using else "PROCEDURE DIVISION."
    )
    parts.append(proc_header)
    parts.append(procedure)
    return "\n".join(parts) + "\n"


def _fold(source: str, *, seed_values: dict[str, str] | None = None):
    ast = parse(source, recovery=FAIL_FAST).ast
    assert ast is not None
    index = ProgramLayoutIndex.build(ast)
    return ConstantFolder().fold(ast, index, seed_values=seed_values)


def _numeric_spec(
    name: str = "WS-NUM",
    integer_digits: int = 2,
    decimal_digits: int = 0,
    is_signed: bool = False,
) -> FieldSpec:
    picture = ("S" if is_signed else "") + f"9({integer_digits})"
    return FieldSpec(
        name=name,
        path=(name,),
        column=name,
        level=5,
        picture=picture,
        usage="DISPLAY",
        category=FieldCategory.NUMERIC,
        size=integer_digits + decimal_digits,
        integer_digits=integer_digits,
        decimal_digits=decimal_digits,
        is_signed=is_signed,
    )


def _constraint(
    spec: FieldSpec, op: str, values: tuple[str, ...], *, negated: bool = False
) -> FieldConstraint:
    record = CobolDataItem(name="WS-REC", level=1, location=SourceLocation(1, 1))
    return FieldConstraint(
        field=ResolvedField(spec=spec, section="working_storage", record=record),
        op=op,
        values=values,
        origin="TEST",
        negated=negated,
    )


# ---------------------------------------------------------------------------
# Gap 1: _sql_flow.py
# ---------------------------------------------------------------------------


class TestSqlFlowEdgeCases:
    def test_insert_from_subselect_emits_caveat(self) -> None:
        result = analyze_sql("INSERT INTO ORDERS SELECT * FROM STAGING")
        assert result.flows == []
        assert result.keys == []
        assert any("sub-select is not traced" in c for c in result.caveats)

    def test_insert_column_value_count_mismatch_emits_caveat(self) -> None:
        result = analyze_sql("INSERT INTO ORDERS (A, B) VALUES (:WS-X)")
        assert result.flows == []
        assert any("2 column(s) for 1 value(s)" in c for c in result.caveats)

    def test_update_with_table_alias_maps_set_and_where_keys(self) -> None:
        result = analyze_sql(
            "UPDATE CUSTOMER C SET C.NAME = :WS-NAME WHERE C.ID = :WS-ID"
        )
        assert result.caveats == []
        assert [(f.host_var, f.table, f.column, f.direction) for f in result.flows] == [
            ("WS-NAME", "CUSTOMER", "NAME", "out")
        ]
        assert [(k.host_var, k.table, k.column) for k in result.keys] == [
            ("WS-ID", "CUSTOMER", "ID")
        ]

    def test_update_row_value_set_emits_caveat_and_keeps_where_keys(self) -> None:
        result = analyze_sql(
            "UPDATE ORDERS SET (A, B) = (:WS-A, :WS-B) WHERE ID = :WS-ID"
        )
        assert result.flows == []
        assert any("row-value SET" in c for c in result.caveats)
        assert [(k.host_var, k.table, k.column) for k in result.keys] == [
            ("WS-ID", "ORDERS", "ID")
        ]

    def test_with_cte_select_into_emits_caveat(self) -> None:
        result = analyze_sql(
            "WITH CTE AS (SELECT C FROM T) SELECT C INTO :WS-X FROM CTE"
        )
        assert result.flows == []
        assert any("common table expression is not traced" in c for c in result.caveats)

    def test_fetch_without_into_returns_empty_result(self) -> None:
        result = analyze_sql("FETCH C1", cursors={"C1": "SELECT A FROM T"})
        assert result.flows == []
        assert result.keys == []
        assert result.caveats == []


# ---------------------------------------------------------------------------
# Gap 3: const_fold.py
# ---------------------------------------------------------------------------


class TestConstFoldEdgeCases:
    def test_divide_into_unknown_divisor_poisons_target(self) -> None:
        source = _free_program(
            "01 WS-DIV PIC 9(3).\n01 WS-TGT PIC 9(3).",
            "MAIN-PARA.\n"
            "    MOVE 10 TO WS-TGT\n"
            "    DIVIDE WS-DIV INTO WS-TGT\n"
            "    DISPLAY WS-TGT\n"
            "    GOBACK.",
        )
        assert "WS-TGT" not in _fold(source).known

    def test_divide_into_unknown_target_stays_unknown(self) -> None:
        source = _free_program(
            "01 WS-DIV PIC 9(3).\n01 WS-TGT PIC 9(3).",
            "MAIN-PARA.\n"
            "    MOVE 2 TO WS-DIV\n"
            "    DIVIDE WS-DIV INTO WS-TGT\n"
            "    DISPLAY WS-TGT\n"
            "    GOBACK.",
        )
        assert "WS-TGT" not in _fold(source).known

    def test_divide_into_by_zero_poisons_target(self) -> None:
        source = _free_program(
            "01 WS-DIV PIC 9(3).\n01 WS-TGT PIC 9(3).",
            "MAIN-PARA.\n"
            "    MOVE 0 TO WS-DIV\n"
            "    MOVE 10 TO WS-TGT\n"
            "    DIVIDE WS-DIV INTO WS-TGT\n"
            "    DISPLAY WS-TGT\n"
            "    GOBACK.",
        )
        assert "WS-TGT" not in _fold(source).known

    def test_divide_remainder_and_call_returning_poisoned_in_undecided_if(self) -> None:
        source = _free_program(
            "01 WS-FLAG PIC X.\n"
            "01 WS-Q PIC 9(3).\n"
            "01 WS-REM PIC 9(3).\n"
            "01 WS-RET PIC 9(3).",
            "MAIN-PARA.\n"
            "    MOVE 7 TO WS-REM\n"
            "    MOVE 5 TO WS-RET\n"
            "    IF WS-FLAG = 'Y'\n"
            "        DIVIDE 10 BY 3 GIVING WS-Q REMAINDER WS-REM\n"
            "        CALL 'SUBPGM' RETURNING WS-RET\n"
            "    END-IF\n"
            "    DISPLAY WS-REM\n"
            "    DISPLAY WS-RET\n"
            "    GOBACK.",
        )
        known = _fold(source).known
        assert "WS-REM" not in known
        assert "WS-RET" not in known

    def test_write_from_when_uncertain_poisons_record(self) -> None:
        source = _free_program(
            env=(
                "ENVIRONMENT DIVISION.\n"
                "INPUT-OUTPUT SECTION.\n"
                "FILE-CONTROL.\n"
                "    SELECT OUT-FILE ASSIGN TO 'OUT'."
            ),
            file_section="FD OUT-FILE.\n01 OUT-REC PIC X(4).",
            working="01 WS-FLAG PIC X.\n01 WS-SRC PIC X(4).",
            procedure=(
                "MAIN-PARA.\n"
                "    MOVE 'INIT' TO OUT-REC\n"
                "    MOVE 'DATA' TO WS-SRC\n"
                "    IF WS-FLAG = 'Y'\n"
                "        EXIT PARAGRAPH\n"
                "    END-IF\n"
                "    WRITE OUT-REC FROM WS-SRC\n"
                "    GOBACK."
            ),
        )
        assert "OUT-REC" not in _fold(source).known

    def test_undecided_if_with_perform_cycle_poisons_without_looping(self) -> None:
        source = _free_program(
            "01 WS-FLAG PIC X.\n01 WS-X PIC 9(3).\n01 WS-SAFE PIC 9(3).",
            "MAIN-PARA.\n"
            "    MOVE 1 TO WS-X\n"
            "    MOVE 42 TO WS-SAFE\n"
            "    IF WS-FLAG = 'Y'\n"
            "        PERFORM CYCLE-A\n"
            "    END-IF\n"
            "    DISPLAY WS-X\n"
            "    DISPLAY WS-SAFE\n"
            "    GOBACK.\n"
            "CYCLE-A.\n"
            "    MOVE 9 TO WS-X\n"
            "    PERFORM CYCLE-B.\n"
            "CYCLE-B.\n"
            "    PERFORM CYCLE-A.",
        )
        known = _fold(source).known
        assert "WS-X" not in known
        assert known.get("WS-SAFE") == "42"

    def test_undecided_if_with_unknown_perform_clears_env(self) -> None:
        source = _free_program(
            "01 WS-FLAG PIC X.\n01 WS-SAFE PIC 9(3).",
            "MAIN-PARA.\n"
            "    MOVE 42 TO WS-SAFE\n"
            "    IF WS-FLAG = 'Y'\n"
            "        PERFORM NO-SUCH-PARA\n"
            "    END-IF\n"
            "    DISPLAY WS-SAFE\n"
            "    GOBACK.",
        )
        assert "WS-SAFE" not in _fold(source).known

    def test_undecided_if_with_goto_clears_env(self) -> None:
        source = _free_program(
            "01 WS-FLAG PIC X.\n01 WS-SAFE PIC 9(3).",
            "MAIN-PARA.\n"
            "    MOVE 42 TO WS-SAFE\n"
            "    IF WS-FLAG = 'Y'\n"
            "        GO TO DONE-PARA\n"
            "    END-IF\n"
            "    DISPLAY WS-SAFE\n"
            "    GOBACK.\n"
            "DONE-PARA.\n"
            "    GOBACK.",
        )
        assert "WS-SAFE" not in _fold(source).known

    def test_decide_logical_three_valued_not_and_or_with_unknown(self) -> None:
        # NOT(unknown) -> undecided, poisons target.
        not_unknown = _free_program(
            "01 WS-UNK PIC 9.\n01 WS-OUT PIC 9.",
            "MAIN-PARA.\n"
            "    MOVE 1 TO WS-OUT\n"
            "    IF NOT (WS-UNK = 1)\n"
            "        MOVE 2 TO WS-OUT\n"
            "    END-IF\n"
            "    DISPLAY WS-OUT\n"
            "    GOBACK.",
        )
        assert "WS-OUT" not in _fold(not_unknown).known

        # False AND unknown -> False (ELSE arm runs deterministically).
        and_short_circuit = _free_program(
            "01 WS-K PIC 9.\n01 WS-UNK PIC 9.\n01 WS-OUT PIC 9.",
            "MAIN-PARA.\n"
            "    MOVE 0 TO WS-K\n"
            "    IF WS-K = 1 AND WS-UNK = 1\n"
            "        MOVE 2 TO WS-OUT\n"
            "    ELSE\n"
            "        MOVE 3 TO WS-OUT\n"
            "    END-IF\n"
            "    DISPLAY WS-OUT\n"
            "    GOBACK.",
        )
        assert _fold(and_short_circuit).known.get("WS-OUT") == "3"

        # True AND unknown -> undecided.
        and_unknown = _free_program(
            "01 WS-K PIC 9.\n01 WS-UNK PIC 9.\n01 WS-OUT PIC 9.",
            "MAIN-PARA.\n"
            "    MOVE 1 TO WS-K\n"
            "    MOVE 1 TO WS-OUT\n"
            "    IF WS-K = 1 AND WS-UNK = 1\n"
            "        MOVE 2 TO WS-OUT\n"
            "    END-IF\n"
            "    DISPLAY WS-OUT\n"
            "    GOBACK.",
        )
        assert "WS-OUT" not in _fold(and_unknown).known

        # True OR unknown -> True (THEN arm runs deterministically).
        or_short_circuit = _free_program(
            "01 WS-K PIC 9.\n01 WS-UNK PIC 9.\n01 WS-OUT PIC 9.",
            "MAIN-PARA.\n"
            "    MOVE 1 TO WS-K\n"
            "    IF WS-K = 1 OR WS-UNK = 1\n"
            "        MOVE 4 TO WS-OUT\n"
            "    ELSE\n"
            "        MOVE 5 TO WS-OUT\n"
            "    END-IF\n"
            "    DISPLAY WS-OUT\n"
            "    GOBACK.",
        )
        assert _fold(or_short_circuit).known.get("WS-OUT") == "4"

        # False OR unknown -> undecided.
        or_unknown = _free_program(
            "01 WS-K PIC 9.\n01 WS-UNK PIC 9.\n01 WS-OUT PIC 9.",
            "MAIN-PARA.\n"
            "    MOVE 0 TO WS-K\n"
            "    MOVE 1 TO WS-OUT\n"
            "    IF WS-K = 1 OR WS-UNK = 1\n"
            "        MOVE 4 TO WS-OUT\n"
            "    END-IF\n"
            "    DISPLAY WS-OUT\n"
            "    GOBACK.",
        )
        assert "WS-OUT" not in _fold(or_unknown).known


# ---------------------------------------------------------------------------
# Gap 5: domains.py
# ---------------------------------------------------------------------------


class TestDomainsNumericEdgeCases:
    def test_numeric_non_zero_figurative_positive_and_negated(self) -> None:
        spec = _numeric_spec("WS-NUM", integer_digits=3)
        pos = solve(spec, [_constraint(spec, "figurative", ("SPACES",), negated=False)])
        assert isinstance(pos, Unsatisfiable)
        assert "cannot be generated equal to SPACES" in pos.reason

        neg = solve(spec, [_constraint(spec, "figurative", ("SPACES",), negated=True)])
        assert isinstance(neg, Witness)

    def test_numeric_in_set_all_members_out_of_bounds_returns_unsatisfiable(
        self,
    ) -> None:
        spec = _numeric_spec("WS-SMALL", integer_digits=2)
        result = solve(spec, [_constraint(spec, "in_set", ("500", "600"))])
        assert isinstance(result, Unsatisfiable)
        assert "empty domain" in result.reason

    def test_numeric_non_finite_and_non_numeric_literals_return_unsatisfiable(
        self,
    ) -> None:
        spec = _numeric_spec("WS-NUM", integer_digits=3)
        for bad_float in ("NaN", "Infinity"):
            res = solve(spec, [_constraint(spec, "eq", (bad_float,))])
            assert isinstance(res, Unsatisfiable)
            assert "not a finite number" in res.reason

        non_num = solve(spec, [_constraint(spec, "eq", ("ABC",))])
        assert isinstance(non_num, Unsatisfiable)
        assert "not a number" in non_num.reason


# ---------------------------------------------------------------------------
# Gap 7: dclgen_check.py
# ---------------------------------------------------------------------------


class TestDclgenCheckQualifiedAlias:
    def test_qualified_table_matches_unqualified_ddl_alias(self) -> None:
        source = (
            "       IDENTIFICATION DIVISION.\n"
            "       PROGRAM-ID. DDLALIAS.\n"
            "       DATA DIVISION.\n"
            "       WORKING-STORAGE SECTION.\n"
            "       01  CUST-ID          PIC X(8).\n"
            "       01  CUST-NAME        PIC X(30).\n"
            "       PROCEDURE DIVISION.\n"
            "           EXEC SQL SELECT CUST_NAME INTO :CUST-NAME\n"
            "                FROM SCH.CUSTOMER WHERE CUST_ID = :CUST-ID END-EXEC.\n"
            "           GOBACK.\n"
        )
        ddl = parse_ddl(
            "CREATE TABLE PROD.CUST_MASTER (CUST_ID CHAR(8) NOT NULL, CUST_NAME CHAR(40));\n"
            "CREATE ALIAS CUSTOMER FOR PROD.CUST_MASTER;"
        )
        ast = parse(source, recovery=FAIL_FAST).ast
        assert ast is not None
        report = DclgenChecker(ddl=ddl).check(ast)
        assert report.ddl is not None
        assert report.ddl["tables"] == {"SCH.CUSTOMER": "PROD.CUST_MASTER"}
        assert ("CUST-NAME", "length") in {
            (v.host_variable, v.kind) for v in report.violations
        }


# ---------------------------------------------------------------------------
# Gap 8: boundary_inventory.py
# ---------------------------------------------------------------------------


class TestBoundaryInventoryEdgeCases:
    def test_unstring_into_delimiter_count_writes_call_args_caller_and_callee(
        self,
    ) -> None:
        caller_src = _free_program(
            "01 WS-LINE PIC X(20).\n"
            "01 WS-PART PIC X(10).\n"
            "01 WS-DELIM PIC X(1).\n"
            "01 WS-CNT PIC 9(2).",
            "MAIN-PARA.\n"
            "    UNSTRING WS-LINE DELIMITED BY ','\n"
            "        INTO WS-PART DELIMITER IN WS-DELIM COUNT IN WS-CNT\n"
            "    END-UNSTRING\n"
            "    CALL 'SUBPGM' USING WS-PART WS-DELIM WS-CNT\n"
            "    GOBACK.",
            program_id="CALLER",
        )
        caller_ast = parse(caller_src, recovery=FAIL_FAST).ast
        assert caller_ast is not None
        caller_index = ProgramLayoutIndex.build(caller_ast)
        report = BoundaryInventoryAnalyzer().analyze(caller_ast, caller_index)
        call_boundary = next(b for b in report.boundaries if b.ref.category == "CALL")
        assert [
            (a.name, a.direction, a.provenance) for a in call_boundary.call_args
        ] == [
            ("WS-PART", "OUT", "caller-dataflow"),
            ("WS-DELIM", "OUT", "caller-dataflow"),
            ("WS-CNT", "OUT", "caller-dataflow"),
        ]

        callee_src = _free_program(
            working="01 WS-LINE PIC X(20).",
            linkage=(
                "01 LK-PART PIC X(10).\n01 LK-DELIM PIC X(1).\n01 LK-CNT PIC 9(2)."
            ),
            using="LK-PART LK-DELIM LK-CNT",
            procedure=(
                "SUB-PARA.\n"
                "    UNSTRING WS-LINE DELIMITED BY ','\n"
                "        INTO LK-PART DELIMITER IN LK-DELIM COUNT IN LK-CNT\n"
                "    END-UNSTRING\n"
                "    GOBACK."
            ),
            program_id="SUBPGM",
        )
        callee_ast = parse(callee_src, recovery=FAIL_FAST).ast
        assert callee_ast is not None
        callee_index = ProgramLayoutIndex.build(callee_ast)
        with_callee = BoundaryInventoryAnalyzer().analyze(
            caller_ast,
            caller_index,
            callee_indexes={"SUBPGM": callee_index},
            callee_asts={"SUBPGM": callee_ast},
        )
        call_b = next(b for b in with_callee.boundaries if b.ref.category == "CALL")
        assert [(a.name, a.direction, a.provenance) for a in call_b.call_args] == [
            ("WS-PART", "IN", "callee-source"),
            ("WS-DELIM", "IN", "callee-source"),
            ("WS-CNT", "IN", "callee-source"),
        ]

    def test_after_call_effect_condition_read_and_write_shaped_read(self) -> None:
        source = _free_program(
            "01 WS-COND PIC X.\n01 WS-ACC PIC 9(3).\n01 WS-OVER PIC 9(3).",
            "MAIN-PARA.\n"
            "    MOVE 1 TO WS-OVER\n"
            "    CALL 'SUBPGM' USING WS-COND WS-ACC WS-OVER\n"
            "    EVALUATE WS-COND\n"
            "        WHEN 'A'\n"
            "            DISPLAY 'OK'\n"
            "    END-EVALUATE\n"
            "    ADD 1 TO WS-ACC\n"
            "    MOVE 2 TO WS-OVER\n"
            "    GOBACK.",
        )
        ast = parse(source, recovery=FAIL_FAST).ast
        assert ast is not None
        index = ProgramLayoutIndex.build(ast)
        report = BoundaryInventoryAnalyzer().analyze(ast, index)
        call_boundary = next(b for b in report.boundaries if b.ref.category == "CALL")
        by_name = {a.name: (a.direction, a.provenance) for a in call_boundary.call_args}
        # Read in EVALUATE condition after CALL -> IN
        assert by_name["WS-COND"] == ("IN", "caller-dataflow")
        # ADD 1 TO WS-ACC reads WS-ACC before writing -> IN
        assert by_name["WS-ACC"] == ("IN", "caller-dataflow")
        # Written before CALL and overwritten (not read) by MOVE after CALL -> OUT
        assert by_name["WS-OVER"] == ("OUT", "caller-dataflow")


# ---------------------------------------------------------------------------
# Gap 10: compiler_checks.py
# ---------------------------------------------------------------------------


class TestCompilerChecksEdgeCases:
    def test_refmod_before_subscript_guard(self) -> None:
        subscript, refmod = CompilerChecks._extract_subscript_and_refmod("(1:2)(3)")
        assert subscript is None
        assert refmod == "1:2"

    def test_comparison_children_walks_when_clause_condition_trees(self) -> None:
        expr = ConditionalExpression("GREATER", SourceLocation(1, 1))
        expr.left_operand = "WS-N"
        expr.right_operand = "5000"

        class _DummyWhen:
            def __init__(self) -> None:
                self.condition_trees = [expr]

        found = list(_comparisons(_DummyWhen(), set()))
        assert len(found) == 1
        assert found[0].left_operand == "WS-N"

        source = _free_program(
            "01 WS-N PIC 9(3).",
            "MAIN-PARA.\n"
            "    EVALUATE TRUE\n"
            "        WHEN WS-N > 5000\n"
            "            DISPLAY 'BIG'\n"
            "    END-EVALUATE\n"
            "    GOBACK.",
        )
        ast = parse(source, recovery=FAIL_FAST).ast
        assert ast is not None
        report = CompilerCheckAnalyzer(["comparison"]).analyze(ast)
        assert any(
            f.kind == "COMPARISON_ALWAYS_FALSE" and f.symbol == "WS-N"
            for f in report.findings
        )


# ---------------------------------------------------------------------------
# Gap 12: bug_patterns.py
# ---------------------------------------------------------------------------


class TestBugPatternsWalkStatementValue:
    def test_statement_strings_logs_failing_to_dict_and_caps_nesting_depth(
        self, caplog
    ) -> None:
        class _BrokenNode:
            def to_dict(self) -> dict[str, str]:
                raise RuntimeError("boom")

        class _FakeStmt:
            def __init__(self) -> None:
                self.broken = _BrokenNode()
                self.shallow = [["SHALLOW-LEAF"]]
                self.too_deep = [[[[[[[["DEEP-LEAF"]]]]]]]]

        with caplog.at_level(
            logging.DEBUG, logger="lucille.cobol.analysis.bug_patterns"
        ):
            strings = list(_statement_strings(_FakeStmt()))

        assert "SHALLOW-LEAF" in strings
        assert "DEEP-LEAF" not in strings
        assert any(
            "cannot serialize _BrokenNode" in rec.message for rec in caplog.records
        )
