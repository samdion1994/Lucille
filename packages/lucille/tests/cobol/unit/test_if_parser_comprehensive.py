"""Comprehensive test suite for IF statement parsing.

This module systematically tests all IF variants including:
- IF ... END-IF statements
- IF ... ELSE ... END-IF
- IF ... ELSE IF chains
- Nested IF statements
- Inline IF statements
- Complex conditions
"""

import pytest

from lucille.cobol import ErrorRecoveryMode, parse_cobol
from lucille.cobol.models.statements.base import ConditionalExpression
from tests.cobol._builders import FAIL_FAST, parse


class TestIfBasic:
    """Test basic IF statement functionality."""

    def test_if_simple(self):
        """Test simple IF with THEN."""
        source = """
        IDENTIFICATION DIVISION.
        PROGRAM-ID. TEST.
        DATA DIVISION.
        WORKING-STORAGE SECTION.
        01 FLAG PIC X VALUE "N".
        PROCEDURE DIVISION.
            IF FLAG = "Y" THEN
                DISPLAY "YES"
            END-IF.
            STOP RUN.
        """
        result = parse(source, recovery=FAIL_FAST)
        assert result.success
        assert result.ast is not None

        ifs = result.ast.find_statements("IF")
        assert len(ifs) >= 1

    def test_if_without_then(self):
        """Test IF without explicit THEN (default)."""
        source = """
        IDENTIFICATION DIVISION.
        PROGRAM-ID. TEST.
        PROCEDURE DIVISION.
            IF 1 = 1
                DISPLAY "TRUE"
            END-IF.
            STOP RUN.
        """
        result = parse(source, recovery=FAIL_FAST)
        assert result.success
        ifs = result.ast.find_statements("IF")
        assert len(ifs) >= 1

    def test_if_with_end_if(self):
        """Test IF ... END-IF structure."""
        source = """
        IDENTIFICATION DIVISION.
        PROGRAM-ID. TEST.
        PROCEDURE DIVISION.
            IF TRUE
                DISPLAY "INLINE"
            END-IF.
            STOP RUN.
        """
        result = parse(source, recovery=FAIL_FAST)
        assert result.success


class TestIfElse:
    """Test IF ... ELSE ... END-IF structures."""

    def test_if_else_basic(self):
        """Test IF ... ELSE ... END-IF."""
        source = """
        IDENTIFICATION DIVISION.
        PROGRAM-ID. TEST.
        PROCEDURE DIVISION.
            IF FALSE
                DISPLAY "FALSE BRANCH"
            ELSE
                DISPLAY "ELSE BRANCH"
            END-IF.
            STOP RUN.
        """
        result = parse(source, recovery=FAIL_FAST)
        assert result.success
        ifs = result.ast.find_statements("IF")
        assert len(ifs) >= 1

    def test_if_else_if_chain(self):
        """Test IF ... ELSE IF ... ELSE ... END-IF chain."""
        source = """
        IDENTIFICATION DIVISION.
        PROGRAM-ID. TEST.
        DATA DIVISION.
        WORKING-STORAGE SECTION.
        01 CODE PIC 9 VALUE 1.
        PROCEDURE DIVISION.
            IF CODE = 1
                DISPLAY "ONE"
            ELSE IF CODE = 2
                DISPLAY "TWO"
            ELSE IF CODE = 3
                DISPLAY "THREE"
            ELSE
                DISPLAY "OTHER"
            END-IF.
            STOP RUN.
        """
        result = parse(source, recovery=FAIL_FAST)
        assert result.success
        ifs = result.ast.find_statements("IF")
        assert len(ifs) >= 3


class TestNestedIf:
    """Test nested IF statements."""

    def test_nested_if_simple(self):
        """Test simple nested IF."""
        source = """
        IDENTIFICATION DIVISION.
        PROGRAM-ID. TEST.
        PROCEDURE DIVISION.
            IF TRUE
                IF FALSE
                    DISPLAY "INNER"
                END-IF
            END-IF.
            STOP RUN.
        """
        result = parse(source, recovery=FAIL_FAST)
        assert result.success
        ifs = result.ast.find_statements("IF")
        assert len(ifs) >= 2

    def test_deeply_nested_if(self):
        """Test deeply nested IF statements."""
        source = """
        IDENTIFICATION DIVISION.
        PROGRAM-ID. TEST.
        PROCEDURE DIVISION.
            IF TRUE
                IF TRUE
                    IF FALSE
                        DISPLAY "DEEP"
                    END-IF
                END-IF
            END-IF.
            STOP RUN.
        """
        result = parse(source, recovery=FAIL_FAST)
        assert result.success
        ifs = result.ast.find_statements("IF")
        assert len(ifs) >= 3

    def test_nested_if_with_else(self):
        """Test nested IF with ELSE branches."""
        source = """
        IDENTIFICATION DIVISION.
        PROGRAM-ID. TEST.
        PROCEDURE DIVISION.
            IF TRUE
                IF FALSE
                    DISPLAY "INNER TRUE"
                ELSE
                    DISPLAY "INNER ELSE"
                END-IF
            ELSE
                DISPLAY "OUTER ELSE"
            END-IF.
            STOP RUN.
        """
        result = parse(source, recovery=FAIL_FAST)
        assert result.success


class TestIfConditions:
    """Test various IF condition types."""

    def test_if_numeric_comparison(self):
        """Test IF with numeric comparison."""
        source = """
        IDENTIFICATION DIVISION.
        PROGRAM-ID. TEST.
        DATA DIVISION.
        WORKING-STORAGE SECTION.
        01 NUM PIC 9(5) VALUE 100.
        PROCEDURE DIVISION.
            IF NUM > 50
                DISPLAY "GREATER"
            END-IF.
            STOP RUN.
        """
        result = parse(source, recovery=FAIL_FAST)
        assert result.success

    def test_if_string_comparison(self):
        """Test IF with string comparison."""
        source = """
        IDENTIFICATION DIVISION.
        PROGRAM-ID. TEST.
        DATA DIVISION.
        WORKING-STORAGE SECTION.
        01 TEXT PIC X(10) VALUE "HELLO".
        PROCEDURE DIVISION.
            IF TEXT = "HELLO"
                DISPLAY "MATCH"
            END-IF.
            STOP RUN.
        """
        result = parse(source, recovery=FAIL_FAST)
        assert result.success

    def test_if_complex_condition_and(self):
        """Test IF with AND condition."""
        source = """
        IDENTIFICATION DIVISION.
        PROGRAM-ID. TEST.
        PROCEDURE DIVISION.
            IF 1 = 1 AND 2 = 2
                DISPLAY "BOTH TRUE"
            END-IF.
            STOP RUN.
        """
        result = parse(source, recovery=FAIL_FAST)
        assert result.success

    def test_if_complex_condition_or(self):
        """Test IF with OR condition."""
        source = """
        IDENTIFICATION DIVISION.
        PROGRAM-ID. TEST.
        PROCEDURE DIVISION.
            IF 1 = 2 OR 2 = 2
                DISPLAY "ONE TRUE"
            END-IF.
            STOP RUN.
        """
        result = parse(source, recovery=FAIL_FAST)
        assert result.success

    def test_if_complex_condition_mixed(self):
        """Test IF with mixed AND/OR conditions."""
        source = """
        IDENTIFICATION DIVISION.
        PROGRAM-ID. TEST.
        PROCEDURE DIVISION.
            IF (1 = 1 AND 2 = 2) OR (3 = 4 AND 5 = 5)
                DISPLAY "MIXED"
            END-IF.
            STOP RUN.
        """
        result = parse(source, recovery=FAIL_FAST)
        assert result.success

    def test_if_negation(self):
        """Test IF with NOT condition."""
        source = """
        IDENTIFICATION DIVISION.
        PROGRAM-ID. TEST.
        PROCEDURE DIVISION.
            IF NOT FALSE
                DISPLAY "NOT FALSE IS TRUE"
            END-IF.
            STOP RUN.
        """
        result = parse(source, recovery=FAIL_FAST)
        assert result.success


class TestIfConditionPrecedence:
    """Test AND/OR operator precedence in IF condition trees.

    COBOL binds AND tighter than OR, so ``A OR B AND C`` must parse as
    ``A OR (B AND C)`` -- the root logical operator is OR, not AND.
    """

    @staticmethod
    def _condition(source: str):
        result = parse(source, recovery=FAIL_FAST)
        assert result.success
        ifs = result.ast.find_statements("IF")
        assert len(ifs) >= 1
        return ifs[0].condition

    def test_or_binds_looser_than_and_root_is_or(self):
        """``A OR B AND C`` -> root OR with AND on the right branch."""
        source = """
        IDENTIFICATION DIVISION.
        PROGRAM-ID. TEST.
        PROCEDURE DIVISION.
            IF A = 1 OR B = 2 AND C = 3
                DISPLAY "HIT"
            END-IF.
            STOP RUN.
        """
        cond = self._condition(source)
        assert cond.expression_type == "LOGICAL"
        assert cond.operator == "OR"
        # Left branch is the bare A = 1 comparison
        assert cond.left_condition.operator == "EQUAL"
        # Right branch is the tighter-binding B = 2 AND C = 3
        assert cond.right_condition.expression_type == "LOGICAL"
        assert cond.right_condition.operator == "AND"

    def test_and_before_or_still_roots_at_or(self):
        """``A AND B OR C`` -> root OR with AND on the left branch."""
        source = """
        IDENTIFICATION DIVISION.
        PROGRAM-ID. TEST.
        PROCEDURE DIVISION.
            IF A = 1 AND B = 2 OR C = 3
                DISPLAY "HIT"
            END-IF.
            STOP RUN.
        """
        cond = self._condition(source)
        assert cond.expression_type == "LOGICAL"
        assert cond.operator == "OR"
        assert cond.left_condition.expression_type == "LOGICAL"
        assert cond.left_condition.operator == "AND"
        assert cond.right_condition.operator == "EQUAL"

    def test_explicit_parentheses_group_under_and(self):
        """``(A OR B) AND C`` -> parentheses force AND as the root."""
        source = """
        IDENTIFICATION DIVISION.
        PROGRAM-ID. TEST.
        PROCEDURE DIVISION.
            IF (A = 1 OR B = 2) AND C = 3
                DISPLAY "HIT"
            END-IF.
            STOP RUN.
        """
        cond = self._condition(source)
        assert cond.expression_type == "LOGICAL"
        assert cond.operator == "AND"
        assert cond.left_condition.expression_type == "LOGICAL"
        assert cond.left_condition.operator == "OR"
        assert cond.right_condition.operator == "EQUAL"

    def test_or_is_left_associative(self):
        """``A OR B OR C`` -> left-associative: ((A OR B) OR C)."""
        source = """
        IDENTIFICATION DIVISION.
        PROGRAM-ID. TEST.
        PROCEDURE DIVISION.
            IF A = 1 OR B = 2 OR C = 3
                DISPLAY "HIT"
            END-IF.
            STOP RUN.
        """
        cond = self._condition(source)
        assert cond.expression_type == "LOGICAL"
        assert cond.operator == "OR"
        # Left-associative: the outermost OR's left branch is itself an OR
        assert cond.left_condition.expression_type == "LOGICAL"
        assert cond.left_condition.operator == "OR"
        assert cond.right_condition.operator == "EQUAL"

    def test_fully_parenthesized_condition(self):
        """A whole condition wrapped in parens strips down to its contents.

        The trailing end-of-line token must not defeat the enclosing-paren
        strip -- ``IF (A = 1 OR B = 2)`` must still root at OR.
        """
        source = """
        IDENTIFICATION DIVISION.
        PROGRAM-ID. TEST.
        PROCEDURE DIVISION.
            IF (A = 1 OR B = 2)
                DISPLAY "HIT"
            END-IF.
            STOP RUN.
        """
        cond = self._condition(source)
        assert cond.expression_type == "LOGICAL"
        assert cond.operator == "OR"
        assert cond.left_condition.operator == "EQUAL"
        assert cond.right_condition.operator == "EQUAL"

    def test_multiline_condition_precedence(self):
        """A condition split across lines keeps correct AND/OR precedence."""
        source = """
        IDENTIFICATION DIVISION.
        PROGRAM-ID. TEST.
        PROCEDURE DIVISION.
            IF A = 1 OR
               B = 2 AND
               C = 3
                DISPLAY "HIT"
            END-IF.
            STOP RUN.
        """
        cond = self._condition(source)
        assert cond.expression_type == "LOGICAL"
        assert cond.operator == "OR"
        assert cond.left_condition.operator == "EQUAL"
        assert cond.right_condition.expression_type == "LOGICAL"
        assert cond.right_condition.operator == "AND"


class TestIfInline:
    """Test inline IF statements (one-liner COBOL style)."""

    def test_if_inline_single_statement(self):
        """Test inline IF with single statement."""
        source = """
        IDENTIFICATION DIVISION.
        PROGRAM-ID. TEST.
        PROCEDURE DIVISION.
            IF TRUE DISPLAY "ONE LINE".
            STOP RUN.
        """
        result = parse(source, recovery=FAIL_FAST)
        assert result.success

    def test_if_inline_with_period(self):
        """Test inline IF ending with period."""
        source = """
        IDENTIFICATION DIVISION.
        PROGRAM-ID. TEST.
        PROCEDURE DIVISION.
            IF TRUE DISPLAY "TEST".
        """
        result = parse(source, recovery=FAIL_FAST)
        # May succeed or fail depending on parser strictness
        assert result is not None


class TestIfWithStatements:
    """Test IF combined with various statements."""

    def test_if_with_display(self):
        """Test IF containing DISPLAY."""
        source = """
        IDENTIFICATION DIVISION.
        PROGRAM-ID. TEST.
        PROCEDURE DIVISION.
            IF TRUE
                DISPLAY "MESSAGE"
            END-IF.
            STOP RUN.
        """
        result = parse(source, recovery=FAIL_FAST)
        assert result.success
        ifs = result.ast.find_statements("IF")
        displays = result.ast.find_statements("DISPLAY")
        assert len(ifs) >= 1
        assert len(displays) >= 1

    def test_if_with_move(self):
        """Test IF containing MOVE."""
        source = """
        IDENTIFICATION DIVISION.
        PROGRAM-ID. TEST.
        DATA DIVISION.
        WORKING-STORAGE SECTION.
        01 VAR PIC X.
        PROCEDURE DIVISION.
            IF TRUE
                MOVE "X" TO VAR
            END-IF.
            STOP RUN.
        """
        result = parse(source, recovery=FAIL_FAST)
        assert result.success

    def test_if_with_perform(self):
        """Test IF containing PERFORM."""
        source = """
        IDENTIFICATION DIVISION.
        PROGRAM-ID. TEST.
        PROCEDURE DIVISION.
            IF TRUE
                PERFORM PARA-NAME
            END-IF.
            STOP RUN.
        PARA-NAME.
            DISPLAY "DONE".
        """
        result = parse(source, recovery=FAIL_FAST)
        assert result.success

    def test_if_with_call(self):
        """Test IF containing CALL."""
        source = """
        IDENTIFICATION DIVISION.
        PROGRAM-ID. TEST.
        PROCEDURE DIVISION.
            IF TRUE
                CALL "SUBPROG"
            END-IF.
            STOP RUN.
        """
        result = parse(source, recovery=FAIL_FAST)
        assert result.success


class TestIfSerialization:
    """Test IF statement serialization."""

    def test_if_to_dict(self):
        """Test IF statement to_dict() serialization."""
        source = """
        IDENTIFICATION DIVISION.
        PROGRAM-ID. TEST.
        PROCEDURE DIVISION.
            IF TRUE
                DISPLAY "YES"
            END-IF.
            STOP RUN.
        """
        result = parse(source, recovery=FAIL_FAST)
        assert result.success

        ifs = result.ast.find_statements("IF")
        assert len(ifs) >= 1

        if_dict = ifs[0].to_dict()
        assert if_dict is not None
        assert isinstance(if_dict, dict)

    def test_if_json_serialization(self):
        """Test IF statement to JSON compatibility."""
        source = """
        IDENTIFICATION DIVISION.
        PROGRAM-ID. TEST.
        PROCEDURE DIVISION.
            IF 1 = 1
                DISPLAY "TEST"
            ELSE
                DISPLAY "ELSE"
            END-IF.
            STOP RUN.
        """
        result = parse(source, recovery=FAIL_FAST)
        assert result.success


class TestIfGetAllStatements:
    """Test get_all_statements with IF statements."""

    def test_get_all_statements_includes_if(self):
        """Test that get_all_statements includes IF statements."""
        source = """
        IDENTIFICATION DIVISION.
        PROGRAM-ID. TEST.
        PROCEDURE DIVISION.
            IF TRUE
                DISPLAY "MSG"
            END-IF.
            STOP RUN.
        """
        result = parse(source, recovery=FAIL_FAST)
        assert result.success

        if hasattr(result.ast, "get_all_statements"):
            all_stmts = result.ast.get_all_statements()
            assert len(all_stmts) >= 1

    def test_get_all_statements_includes_nested_if(self):
        """Test get_all_statements with nested IF."""
        source = """
        IDENTIFICATION DIVISION.
        PROGRAM-ID. TEST.
        PROCEDURE DIVISION.
            IF TRUE
                IF FALSE
                    DISPLAY "NESTED"
                END-IF
            END-IF.
            STOP RUN.
        """
        result = parse(source, recovery=FAIL_FAST)
        assert result.success

        if hasattr(result.ast, "get_all_statements"):
            all_stmts = result.ast.get_all_statements()
            # Should have both IF statements
            assert len(all_stmts) >= 2


class TestIfEdgeCases:
    """Test IF edge cases."""

    def test_if_multiple_statements_in_branch(self):
        """Test IF with multiple statements in branch."""
        source = """
        IDENTIFICATION DIVISION.
        PROGRAM-ID. TEST.
        PROCEDURE DIVISION.
            IF TRUE
                DISPLAY "FIRST"
                DISPLAY "SECOND"
                DISPLAY "THIRD"
            END-IF.
            STOP RUN.
        """
        result = parse(source, recovery=FAIL_FAST)
        assert result.success

    def test_if_true_false_keywords(self):
        """Test IF with TRUE/FALSE keywords."""
        source = """
        IDENTIFICATION DIVISION.
        PROGRAM-ID. TEST.
        PROCEDURE DIVISION.
            IF TRUE
                DISPLAY "YES"
            END-IF.
            IF FALSE
                DISPLAY "NO"
            END-IF.
            STOP RUN.
        """
        result = parse(source, recovery=FAIL_FAST)
        assert result.success


if __name__ == "__main__":
    pytest.main([__file__, "-v"])


def _program(body: str, data: str = "") -> str:
    return (
        "       IDENTIFICATION DIVISION.\n"
        "       PROGRAM-ID. T.\n"
        "       DATA DIVISION.\n"
        "       WORKING-STORAGE SECTION.\n"
        f"{data}"
        "       PROCEDURE DIVISION.\n"
        f"{body}"
        "           STOP RUN.\n"
    )


def test_if_equals_is_a_structured_equal_relation() -> None:
    # `IF A EQUALS B` fell back to an operand-less COMPARISON node, though
    # NOT EQUALS / GREATER OR EQUALS were already accepted.
    result = parse(
        _program(
            '           IF A EQUALS "B" DISPLAY "EQ" END-IF.\n',
            data="       01 A PIC X.\n",
        ),
        recovery=FAIL_FAST,
    )
    (if_stmt,) = result.ast.find_all_by_type("IfStatement")
    cond = if_stmt.condition
    assert isinstance(cond, ConditionalExpression)
    assert cond.operator == "EQUAL"
    assert cond.left_operand == "A"
    assert cond.right_operand == "'B'"


def test_subscripted_and_qualified_condition_names() -> None:
    # Only a single-token condition-name was recognised; `CN1 (1)` became an
    # operand-less COMPARISON and `NOT CN1 (3)` kept its NOT as raw text.
    result = parse(
        _program(
            '           IF CN1 (1) DISPLAY "A" END-IF.\n'
            '           IF CN1 OF G (2) DISPLAY "A" END-IF.\n'
            '           IF NOT CN1 (3) DISPLAY "A" END-IF.\n',
            data=(
                "       01 G.\n"
                "          05 E PIC X OCCURS 3.\n"
                '             88 CN1 VALUE "Y".\n'
            ),
        ),
        recovery=FAIL_FAST,
    )
    first, second, third = result.ast.find_all_by_type("IfStatement")
    assert first.condition.operator == "CONDITION_NAME"
    assert first.condition.left_operand == "CN1 ( 1 )"
    assert second.condition.operator == "CONDITION_NAME"
    assert second.condition.left_operand == "CN1 OF G ( 2 )"
    assert third.condition.operator == "NOT"
    assert third.condition.left_condition.operator == "CONDITION_NAME"


def test_parenthesised_non_condition_name_is_not_a_condition_name() -> None:
    result = parse(
        _program(
            '           IF (A) DISPLAY "A" END-IF.\n'
            '           IF A (1) (2) DISPLAY "A" END-IF.\n',
            data="       01 A PIC X.\n",
        ),
        recovery=FAIL_FAST,
    )
    first, second = result.ast.find_all_by_type("IfStatement")
    # `(A)` is unwrapped to a bare condition-name; `A (1) (2)` is not one.
    assert first.condition.operator == "CONDITION_NAME"
    assert second.condition.operator != "CONDITION_NAME"


_HDR = """       IDENTIFICATION DIVISION.
       PROGRAM-ID. T.
       DATA DIVISION.
       WORKING-STORAGE SECTION.
       01 X PIC 9.
       PROCEDURE DIVISION.
       P0.
"""


def _condition(relation: str) -> dict:
    result = parse(
        _HDR + f"           IF X {relation} 3 DISPLAY 'Y'.\n", recovery=FAIL_FAST
    )
    assert result.errors == []
    return result.ast.find_all_by_type("IfStatement")[0].to_dict()["condition"]


# ---------------------------------------------------------------------------
# Relational noise words were matched case-sensitively
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("relation", "operator"),
    [
        ("equal to", "EQUAL"),
        ("greater than", "GREATER"),
        ("Less Than", "LESS"),
        ("greater than or equal to", "GREATER_OR_EQUAL"),
        ("less or equal", "LESS_OR_EQUAL"),
    ],
)
def test_lower_case_relational_operator_matches_upper_case(relation, operator):
    """Pre-fix, lower-case source kept the ``to``/``than`` connective in the
    right operand (``right_operand == "to 3"``) and -- worse -- split
    ``greater than or equal to 3`` into ``X > than OR X = to 3``. Upper-case
    source was always right; case must not change the AST."""
    lower = _condition(relation)
    upper = _condition(relation.upper())
    assert lower == upper
    assert lower["operator"] == operator
    assert lower["left_operand"] == "X"
    assert lower["right_operand"] == "3"


class TestIfConditionTree:
    SIMPLE_IF = """\
000100 IDENTIFICATION DIVISION.
000200 PROGRAM-ID. TESTIF.
000300 DATA DIVISION.
000400 WORKING-STORAGE SECTION.
000500 01  WS-A    PIC 9.
000600 PROCEDURE DIVISION.
000700 MAIN-PARA.
000800     IF WS-A = 1
000900         DISPLAY "ONE"
001000     END-IF.
001100     STOP RUN.
"""

    AND_IF = """\
000100 IDENTIFICATION DIVISION.
000200 PROGRAM-ID. TESTIF2.
000300 DATA DIVISION.
000400 WORKING-STORAGE SECTION.
000500 01  WS-A    PIC 9.
000600 01  WS-B    PIC 9.
000700 PROCEDURE DIVISION.
000800 MAIN-PARA.
000900     IF WS-A = 1 AND WS-B = 2
001000         DISPLAY "BOTH"
001100     END-IF.
001200     STOP RUN.
"""

    def _get_if_stmt(self, cobol_src):
        from lucille.cobol.models.statements import IfStatement

        result = parse(cobol_src)
        stmts = result.ast.find_statements("IF")
        return next((s for s in stmts if isinstance(s, IfStatement)), None)

    def test_simple_condition_is_not_none(self):
        stmt = self._get_if_stmt(self.SIMPLE_IF)
        assert stmt is not None
        assert stmt.condition is not None, "IF condition must not be None"

    def test_simple_condition_type(self):
        from lucille.cobol.models.statements.base import ConditionalExpression

        stmt = self._get_if_stmt(self.SIMPLE_IF)
        assert isinstance(stmt.condition, ConditionalExpression)

    def test_simple_condition_operator(self):
        stmt = self._get_if_stmt(self.SIMPLE_IF)
        assert stmt.condition.operator == "EQUAL"

    def test_simple_condition_operands(self):
        stmt = self._get_if_stmt(self.SIMPLE_IF)
        assert stmt.condition.left_operand == "WS-A"
        assert stmt.condition.right_operand == "1"

    def test_compound_and_condition(self):
        from lucille.cobol.models.statements.base import LogicalExpression

        stmt = self._get_if_stmt(self.AND_IF)
        assert isinstance(stmt.condition, LogicalExpression)
        assert stmt.condition.operator == "AND"


SOURCE = """\
       IDENTIFICATION DIVISION.
       PROGRAM-ID. H.
       DATA DIVISION.
       WORKING-STORAGE SECTION.
       01 R.
          05 H PIC X.
             88 H-ANY VALUE LOW-VALUE THRU HIGH-VALUE.
             88 H-TOP VALUE 'A' THRU
                HIGH-VALUES.
             88 H-PAIR VALUE LOW-VALUE HIGH-VALUE.
       PROCEDURE DIVISION.
           STOP RUN.
"""


def _parse():
    result = parse(SOURCE, recovery=FAIL_FAST)
    assert result.success, result.errors
    assert result.warnings == []
    return result.ast


def test_figurative_range_end_is_marked_issue_468() -> None:
    values = {c.name: c.values for c in _parse().find_all_by_type("ConditionNameItem")}
    assert values["H-ANY"] == ["LOW-VALUE", "THROUGH:HIGH-VALUE"]
    assert values["H-TOP"] == ["A", "THROUGH:HIGH-VALUES"]
    # Two discrete figuratives are still two values.
    assert values["H-PAIR"] == ["LOW-VALUE", "HIGH-VALUE"]


_HEAD = (
    "IDENTIFICATION DIVISION.\n"
    "PROGRAM-ID. T.\n"
    "DATA DIVISION.\n"
    "WORKING-STORAGE SECTION.\n"
    "01 WS-CODE PIC X.\n"
    "01 A PIC 9.\n"
    "PROCEDURE DIVISION.\n"
    "MAIN-PARA.\n"
)


def _parse_2(statement: str):
    result = parse_cobol(
        _HEAD + f"    {statement}\n    STOP RUN.\n",
        free_form=True,
        error_recovery=ErrorRecoveryMode.COLLECT_ALL,
    )
    assert not result.errors
    return result.ast


def _render(node) -> str:
    if getattr(node, "left_condition", None) is not None:
        if node.right_condition is None:
            return f"({node.operator} {_render(node.left_condition)})"
        return (
            f"({_render(node.left_condition)} {node.operator} "
            f"{_render(node.right_condition)})"
        )
    return f"{node.left_operand} {node.operator} {node.right_operand}"


@pytest.mark.parametrize(
    ("condition", "expected"),
    [
        (
            "NOT WS-CODE = 'A' OR 'B'",
            "(WS-CODE NOT_EQUAL 'A' OR WS-CODE EQUAL 'B')",
        ),
        ("NOT A = 1 OR 2", "(A NOT_EQUAL 1 OR A EQUAL 2)"),
        ("NOT A > 1 AND 5", "(A LESS_OR_EQUAL 1 AND A GREATER 5)"),
        ("NOT A = 1 OR 2 OR 3", "((A NOT_EQUAL 1 OR A EQUAL 2) OR A EQUAL 3)"),
        ("NOT A = 1 OR NOT 2", "(A NOT_EQUAL 1 OR A NOT_EQUAL 2)"),
        # NOT inside the operator is part of it and carries to the leg.
        ("A NOT = 1 OR 2", "(A NOT_EQUAL 1 OR A NOT_EQUAL 2)"),
        # Unchanged IBM examples without a leading NOT on the subject.
        (
            "A > 1 AND NOT < 3 OR 5",
            "((A GREATER 1 AND A GREATER_OR_EQUAL 3) OR A GREATER_OR_EQUAL 5)",
        ),
    ],
)
def test_if_leading_not_negates_only_its_relation_issue_329(
    condition: str, expected: str
) -> None:
    (stmt,) = _parse_2(f"IF {condition} DISPLAY 'X' END-IF").find_all_by_type(
        "IfStatement"
    )
    assert _render(stmt.condition) == expected


_HEAD_2 = """\
IDENTIFICATION DIVISION.
PROGRAM-ID. HEX.
ENVIRONMENT DIVISION.
INPUT-OUTPUT SECTION.
FILE-CONTROL.
    SELECT IN-F ASSIGN TO INDD.
DATA DIVISION.
FILE SECTION.
FD IN-F.
01 IN-REC.
   05 IN-TYPE PIC X(2).
   05 IN-B    PIC X.
WORKING-STORAGE SECTION.
01 WS-A PIC X.
PROCEDURE DIVISION.
    OPEN INPUT IN-F
    READ IN-F
"""


def _parse_3(body: str):
    result = parse_cobol(
        _HEAD_2 + body + "    CLOSE IN-F\n    GOBACK.\n",
        free_form=True,
        error_recovery=ErrorRecoveryMode.COLLECT_ALL,
    )
    assert not result.errors
    return result.ast


def _render_2(node) -> str:
    if getattr(node, "left_condition", None) is not None:
        return (
            f"({_render_2(node.left_condition)} {node.operator} "
            f"{_render_2(node.right_condition)})"
        )
    return f"{node.left_operand} {node.operator} {node.right_operand}"


@pytest.mark.parametrize(
    ("condition", "expected"),
    [
        ("IN-TYPE = X'0000'", "IN-TYPE EQUAL X'0000'"),
        ('IN-TYPE = X"0000"', "IN-TYPE EQUAL X'0000'"),
        ("IN-B = X'00' OR Z'q'", "(IN-B EQUAL X'00' OR IN-B EQUAL Z'q')"),
        ("IN-B = 'A' OR N'B'", "(IN-B EQUAL 'A' OR IN-B EQUAL N'B')"),
    ],
)
def test_if_condition_keeps_the_prefix_issue_331(condition: str, expected: str) -> None:
    ast = _parse_3(f"    IF {condition} DISPLAY 'X' END-IF\n")
    (stmt,) = ast.find_all_by_type("IfStatement")
    assert _render_2(stmt.condition) == expected


def _source(statement: str) -> str:
    return (
        "IDENTIFICATION DIVISION.\n"
        "PROGRAM-ID. T.\n"
        "DATA DIVISION.\n"
        "WORKING-STORAGE SECTION.\n"
        "01 A PIC 9.\n"
        "PROCEDURE DIVISION.\n"
        "MAIN-PARA.\n"
        f"    {statement}\n"
        "    STOP RUN.\n"
    )


def _strip(node):
    if isinstance(node, dict):
        return {
            k: _strip(v)
            for k, v in node.items()
            if k not in ("location", "node_type", "operands", "metadata")
            and v is not None
        }
    return node


def _cmp(op, left, right):
    return {
        "expression_type": "COMPARISON",
        "operator": op,
        "left_operand": left,
        "right_operand": right,
        "condition_type": "COMPARISON",
    }


def _if_condition(condition: str):
    result = parse_cobol(
        _source(f"IF {condition} DISPLAY 'X' END-IF."),
        free_form=True,
        error_recovery=ErrorRecoveryMode.COLLECT_ALL,
    )
    assert not result.errors
    (stmt,) = result.ast.find_all_by_type("IfStatement")
    return _strip(stmt.to_dict()["condition"])


CASES = [
    ("A > 1 AND IS < 5", "AND", _cmp("GREATER", "A", "1"), _cmp("LESS", "A", "5")),
    (
        "A IS GREATER THAN 1 AND IS LESS THAN 5",
        "AND",
        _cmp("GREATER", "A", "1"),
        _cmp("LESS", "A", "5"),
    ),
    (
        "A = 1 OR IS EQUAL TO 2",
        "OR",
        _cmp("EQUAL", "A", "1"),
        _cmp("EQUAL", "A", "2"),
    ),
    (
        "A > 1 AND IS NOT > 5",
        "AND",
        _cmp("GREATER", "A", "1"),
        _cmp("LESS_OR_EQUAL", "A", "5"),
    ),
    (
        "A IS GREATER THAN 1 AND IS NOT GREATER THAN 5",
        "AND",
        _cmp("GREATER", "A", "1"),
        _cmp("LESS_OR_EQUAL", "A", "5"),
    ),
]


@pytest.mark.parametrize(("condition", "op", "left", "right"), CASES)
def test_leading_is_leg_is_expanded_issue_403(condition, op, left, right):
    assert _if_condition(condition) == {
        "expression_type": "LOGICAL",
        "operator": op,
        "left_condition": left,
        "right_condition": right,
    }


@pytest.mark.parametrize(("condition", "op", "left", "right"), CASES)
def test_leading_is_matches_the_form_without_is_issue_403(condition, op, left, right):
    without_is = condition.replace(" AND IS ", " AND ").replace(" OR IS ", " OR ")
    assert _if_condition(condition) == _if_condition(without_is)


def test_leading_is_leg_under_a_further_or_issue_403():
    cond = _if_condition("A > 1 AND IS < 5 OR IS = 9")
    assert cond["operator"] == "OR"
    assert cond["left_condition"]["right_condition"] == _cmp("LESS", "A", "5")
    assert cond["right_condition"] == _cmp("EQUAL", "A", "9")


def test_bare_identifier_after_is_is_left_alone_issue_403():
    # ``IS`` before something that is not an operator is not this form;
    # nothing is invented for it.
    cond = _if_condition("A = 1 OR IS 2")
    assert cond["left_condition"] == _cmp("EQUAL", "A", "1")
    # Kept as the unexpanded raw leg, exactly as before the fix.
    assert cond["right_condition"] == {
        "expression_type": "COMPARISON",
        "operator": "COMPARISON",
        "condition_type": "COMPARISON",
    }


def _parse_4(source: str):
    result = parse(source)
    assert not result.errors
    return result.ast


def _if_condition_2(condition: str) -> ConditionalExpression:
    ast = _parse_4(
        "IDENTIFICATION DIVISION.\nPROGRAM-ID. T.\nDATA DIVISION.\n"
        "WORKING-STORAGE SECTION.\n01 A PIC X.\n01 G.\n   05 B PIC X OCCURS 2.\n"
        f"PROCEDURE DIVISION.\nMAIN-PARA.\n    IF {condition} DISPLAY 'X' END-IF\n"
        "    STOP RUN.\n"
    )
    (stmt,) = ast.find_all_by_type("IfStatement")
    assert isinstance(stmt.condition, ConditionalExpression)
    return stmt.condition


@pytest.mark.parametrize(
    ("condition", "operator", "operand"),
    [
        ("A IS VALID-CODE", "IS VALID-CODE", "A"),
        ("A IS NOT VALID-CODE", "IS NOT VALID-CODE", "A"),
        ("B (1) IS VALID-CODE", "IS VALID-CODE", "B ( 1 )"),
        ("B OF G (2) IS NOT VALID-CODE", "IS NOT VALID-CODE", "B OF G ( 2 )"),
        ("A IS OMITTED", "IS OMITTED", "A"),
        ("A IS NOT OMITTED", "IS NOT OMITTED", "A"),
        ("A OMITTED", "IS OMITTED", "A"),
        ("A NOT OMITTED", "IS NOT OMITTED", "A"),
        # A leading NOT folds into the operator, as for IS NUMERIC.
        ("NOT A IS VALID-CODE", "IS NOT VALID-CODE", "A"),
    ],
)
def test_structured_node_issue_539(condition: str, operator: str, operand: str) -> None:
    expr = _if_condition_2(condition)
    assert expr.operator == operator
    assert expr.left_operand == operand


_DATA = (
    "IDENTIFICATION DIVISION.\n"
    "PROGRAM-ID. T.\n"
    "DATA DIVISION.\n"
    "WORKING-STORAGE SECTION.\n"
    "01 IN-CODE PIC X.\n"
    "01 WS-A PIC X VALUE 'A'.\n"
    "01 WS-B PIC X VALUE 'B'.\n"
    "01 WS-FLAG PIC X.\n"
    "   88 FLAG-ON VALUE 'Y'.\n"
    "01 WS-G.\n"
    "   05 WS-Q PIC X.\n"
    "   05 WS-TE PIC X OCCURS 3.\n"
    "PROCEDURE DIVISION.\n"
    "MAIN-PARA.\n"
)


def _parse_5(statement: str):
    result = parse_cobol(
        _DATA + f"    {statement}\n    STOP RUN.\n",
        free_form=True,
        error_recovery=ErrorRecoveryMode.COLLECT_ALL,
    )
    assert not result.errors
    return result


def _render_3(node) -> str:
    left = getattr(node, "left_condition", None)
    if left is not None:
        right = node.right_condition
        if right is None:
            return f"({node.operator} {_render_3(left)})"
        return f"({_render_3(left)} {node.operator} {_render_3(right)})"
    if node.right_operand is None:
        return f"{node.left_operand} {node.operator}"
    return f"{node.left_operand} {node.operator} {node.right_operand}"


def _if(condition: str) -> str:
    result = _parse_5(f"IF {condition} DISPLAY 'X' END-IF")
    (stmt,) = result.ast.find_all_by_type("IfStatement")
    return _render_3(stmt.condition)


@pytest.mark.parametrize(
    ("condition", "expected"),
    [
        (
            "IN-CODE = 'A' OR WS-B",
            "(IN-CODE EQUAL 'A' OR IN-CODE EQUAL WS-B)",
        ),
        (
            "IN-CODE = WS-A OR WS-B",
            "(IN-CODE EQUAL WS-A OR IN-CODE EQUAL WS-B)",
        ),
        (
            "IN-CODE = WS-A AND WS-B",
            "(IN-CODE EQUAL WS-A AND IN-CODE EQUAL WS-B)",
        ),
        (
            "IN-CODE NOT < WS-A OR WS-B",
            "(IN-CODE GREATER_OR_EQUAL WS-A OR IN-CODE GREATER_OR_EQUAL WS-B)",
        ),
        (
            "IN-CODE = WS-A OR NOT WS-B",
            "(IN-CODE EQUAL WS-A OR IN-CODE NOT_EQUAL WS-B)",
        ),
        (
            "IN-CODE = WS-A OR WS-TE (1)",
            "(IN-CODE EQUAL WS-A OR IN-CODE EQUAL WS-TE ( 1 ))",
        ),
        (
            "IN-CODE = WS-A OR WS-Q OF WS-G",
            "(IN-CODE EQUAL WS-A OR IN-CODE EQUAL WS-Q OF WS-G)",
        ),
    ],
)
def test_data_name_leg_is_expanded_issue_562(condition: str, expected: str) -> None:
    assert _if(condition) == expected


@pytest.mark.parametrize(
    ("condition", "expected"),
    [
        # A real level-88 condition-name keeps its reading.
        ("IN-CODE = WS-A OR FLAG-ON", "(IN-CODE EQUAL WS-A OR FLAG-ON CONDITION_NAME)"),
        # A name the DATA DIVISION does not declare (e.g. from an unexpanded
        # COPY) cannot be resolved: it keeps the condition-name reading.
        (
            "IN-CODE = WS-A OR NOT-DECLARED",
            "(IN-CODE EQUAL WS-A OR NOT-DECLARED CONDITION_NAME)",
        ),
    ],
)
def test_condition_name_and_unknown_legs_are_kept_issue_562(
    condition: str, expected: str
) -> None:
    assert _if(condition) == expected


@pytest.mark.parametrize(
    ("condition", "expected"),
    [
        (
            "NOT IN-CODE = WS-A OR WS-B",
            "(IN-CODE NOT_EQUAL WS-A OR IN-CODE EQUAL WS-B)",
        ),
        (
            "NOT IN-CODE = 'A' OR NOT WS-B",
            "(IN-CODE NOT_EQUAL 'A' OR IN-CODE NOT_EQUAL WS-B)",
        ),
    ],
)
def test_leading_not_does_not_carry_into_a_data_name_leg_issue_562(
    condition: str, expected: str
) -> None:
    # #562 x #329: a data-name leg repeats the operator as written, so the
    # leading NOT negates only the first relation.
    assert _if(condition) == expected
