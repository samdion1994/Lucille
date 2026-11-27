"""Statement AST nodes: edge cases, module exports and an end-to-end workflow."""

from lucille.cobol.models.ast_base import ASTNode, SourceLocation
from lucille.cobol.models.statements import (
    ArithmeticExpression,
    CallStatement,
    CobolExpression,
    CobolStatement,
    ComputeStatement,
    ConditionalExpression,
    DisplayStatement,
    FunctionCall,
    LogicalExpression,
    MoveStatement,
    PerformStatement,
    SelectStatement,
)


class TestEdgeCasesAndErrorConditions:
    """Test edge cases and error conditions for comprehensive coverage."""

    def test_empty_operands_handling(self):
        """Test statements with empty operand lists."""
        location = SourceLocation(1, 1)

        # Test each statement type with no operands
        statements = [
            CobolStatement("EMPTY", location),
            MoveStatement(location),
            DisplayStatement(location),
            PerformStatement(location),
            ComputeStatement(location),
            CallStatement(location),
            SelectStatement(location),
        ]

        for stmt in statements:
            assert stmt.operands == []
            result = stmt.to_dict()
            assert "operands" in result
            assert result["operands"] == []

    def test_none_values_in_expressions(self):
        """Test expressions with None values."""
        location = SourceLocation(1, 1)

        # Test ArithmeticExpression with None operands
        arith = ArithmeticExpression("+", location)
        result = arith.to_dict()
        assert result["left_operand"] is None
        assert result["right_operand"] is None

        # Test ConditionalExpression with None operands
        cond = ConditionalExpression("=", location)
        result = cond.to_dict()
        assert result["left_operand"] is None
        assert result["right_operand"] is None

        # Test LogicalExpression with None conditions
        logic = LogicalExpression("AND", location)
        result = logic.to_dict()
        assert result["left_condition"] is None
        assert result["right_condition"] is None

    def test_complex_nested_structures(self):
        """Test complex nested expression structures."""
        location = SourceLocation(1, 1)

        # Create deeply nested structure: ((A + B) * (C - D)) > ((E / F) + G)

        # Left side: (A + B) * (C - D)
        add_expr = ArithmeticExpression("+", location)
        add_expr.set_left_operand("A")
        add_expr.set_right_operand("B")

        sub_expr = ArithmeticExpression("-", location)
        sub_expr.set_left_operand("C")
        sub_expr.set_right_operand("D")

        mul_expr = ArithmeticExpression("*", location)
        mul_expr.set_left_operand(add_expr)
        mul_expr.set_right_operand(sub_expr)

        # Right side: (E / F) + G
        div_expr = ArithmeticExpression("/", location)
        div_expr.set_left_operand("E")
        div_expr.set_right_operand("F")

        add_expr2 = ArithmeticExpression("+", location)
        add_expr2.set_left_operand(div_expr)
        add_expr2.set_right_operand("G")

        # Overall comparison
        comp_expr = ConditionalExpression(">", location)
        comp_expr.set_left_operand(mul_expr)
        comp_expr.set_right_operand(add_expr2)

        # Test serialization works for deeply nested structure
        result = comp_expr.to_dict()

        # Verify structure is preserved
        assert result["operator"] == ">"
        assert isinstance(result["left_operand"], dict)
        assert isinstance(result["right_operand"], dict)

        # Verify nested expressions are properly serialized
        left_side = result["left_operand"]
        assert left_side["operator"] == "*"
        assert isinstance(left_side["left_operand"], dict)
        assert isinstance(left_side["right_operand"], dict)

    def test_duplicate_operand_edge_cases(self):
        """Test edge cases with duplicate operands."""
        location = SourceLocation(1, 1)

        # Test MoveStatement adding same variable as source and target
        move_stmt = MoveStatement(location)
        move_stmt.set_source("WS-VAR")
        move_stmt.add_target("WS-VAR")  # Same as source

        # Should appear only once in operands
        assert move_stmt.operands.count("WS-VAR") == 1

        # Test CallStatement with same parameter in using and giving
        call_stmt = CallStatement(location)
        call_stmt.set_called_program("PROG")
        call_stmt.add_using_parameter("WS-PARAM")
        call_stmt.set_giving_parameter("WS-PARAM")  # Same as using

        # Should appear only once in operands (besides program name)
        assert call_stmt.operands.count("WS-PARAM") == 1

    def test_metadata_inheritance(self):
        """Test that all statement and expression classes properly inherit metadata."""
        location = SourceLocation(1, 1)

        all_classes = [
            CobolStatement("TEST", location),
            MoveStatement(location),
            DisplayStatement(location),
            PerformStatement(location),
            ComputeStatement(location),
            CallStatement(location),
            SelectStatement(location),
            CobolExpression("TEST", location),
            ArithmeticExpression("+", location),
            ConditionalExpression("=", location),
            LogicalExpression("AND", location),
            FunctionCall("TEST", location),
        ]

        for instance in all_classes:
            # All should inherit from ASTNode
            assert isinstance(instance, ASTNode)

            # All should have metadata
            assert hasattr(instance, "_metadata")

            # All should have to_dict method
            assert hasattr(instance, "to_dict")

            # to_dict should include metadata
            result = instance.to_dict()
            assert "metadata" in result


# Module-level tests
def test_statements_module_exports():
    """Test that the statements module exports all expected symbols."""
    import lucille.cobol.models.statements as stmt_module

    # Test module has __all__
    assert hasattr(stmt_module, "__all__")

    # Test all expected classes are accessible
    expected_classes = [
        "CobolStatement",
        "MoveStatement",
        "DisplayStatement",
        "PerformStatement",
        "ComputeStatement",
        "CallStatement",
        "SelectStatement",
        "CobolExpression",
        "ArithmeticExpression",
        "ConditionalExpression",
        "LogicalExpression",
        "FunctionCall",
    ]

    for class_name in expected_classes:
        assert hasattr(stmt_module, class_name)


def test_integration_with_ast_base():
    """Test integration with AST base classes."""
    from lucille.cobol.models.ast_base import SourceLocation

    location = SourceLocation(1, 1)

    # Test that we can create instances with SourceLocation
    stmt = CobolStatement("TEST", location)
    assert stmt.location == location

    expr = CobolExpression("TEST", location)
    assert expr.location == location


def test_comprehensive_workflow_integration():
    """Test comprehensive workflow with multiple statement types."""
    location = SourceLocation(1, 1)

    # Create a PERFORM statement that uses an expression
    perform_stmt = PerformStatement(location)
    perform_stmt.set_target_paragraph("PROCESS-RECORDS")

    # Create an UNTIL condition with nested expressions
    # UNTIL (RECORD-COUNT >= MAX-RECORDS) OR (EOF-FLAG = 'Y')

    # Left condition: RECORD-COUNT >= MAX-RECORDS
    left_cond = ConditionalExpression(">=", SourceLocation(1, 20))
    left_cond.set_left_operand("RECORD-COUNT")
    left_cond.set_right_operand("MAX-RECORDS")

    # Right condition: EOF-FLAG = 'Y'
    right_cond = ConditionalExpression("=", SourceLocation(1, 50))
    right_cond.set_left_operand("EOF-FLAG")
    right_cond.set_right_operand("'Y'")

    # Combine with OR
    or_expr = LogicalExpression("OR", SourceLocation(1, 40))
    or_expr.set_left_condition(left_cond)
    or_expr.set_right_condition(right_cond)

    perform_stmt.set_until_clause(or_expr)

    # Test complete serialization
    result = perform_stmt.to_dict()

    # Verify structure
    assert result["statement_type"] == "PERFORM"
    assert result["perform_type"] == "UNTIL"
    assert result["target_paragraph"] == "PROCESS-RECORDS"

    # Verify nested condition structure
    until_cond = result["until_condition"]
    assert until_cond["operator"] == "OR"

    left_serialized = until_cond["left_condition"]
    assert left_serialized["operator"] == ">="
    assert left_serialized["left_operand"] == "RECORD-COUNT"
    assert left_serialized["right_operand"] == "MAX-RECORDS"

    right_serialized = until_cond["right_condition"]
    assert right_serialized["operator"] == "="
    assert right_serialized["left_operand"] == "EOF-FLAG"
    assert right_serialized["right_operand"] == "'Y'"
