"""Expression AST nodes: arithmetic, conditional, logical and function calls."""

from lucille.cobol.models.ast_base import ASTNode, SourceLocation
from lucille.cobol.models.statements import (
    ArithmeticExpression,
    CobolExpression,
    ConditionalExpression,
    FunctionCall,
    LogicalExpression,
)


class TestCobolExpression:
    """Test the CobolExpression base class."""

    def test_cobol_expression_creation(self):
        """Test CobolExpression creation."""
        location = SourceLocation(70, 15)
        expr = CobolExpression("TEST", location)

        assert expr.expression_type == "TEST"
        assert expr.node_type == "Expression"
        assert expr.location == location

    def test_cobol_expression_to_dict(self):
        """Test CobolExpression to_dict method."""
        location = SourceLocation(75, 20)
        expr = CobolExpression("BOOLEAN", location)

        result = expr.to_dict()

        assert result["node_type"] == "Expression"
        assert result["expression_type"] == "BOOLEAN"
        assert "location" in result
        assert "metadata" in result

        # Verify location structure
        assert result["location"]["line"] == 75
        assert result["location"]["column"] == 20

    def test_cobol_expression_inheritance(self):
        """Test CobolExpression inheritance from ASTNode."""
        location = SourceLocation(1, 1)
        expr = CobolExpression("LOGICAL", location)

        # Should inherit ASTNode methods
        assert isinstance(expr, ASTNode)
        assert hasattr(expr, "children")
        assert hasattr(expr, "add_child")
        assert hasattr(expr, "location")
        assert hasattr(expr, "_metadata")


class TestArithmeticExpression:
    """Test the ArithmeticExpression class."""

    def test_arithmetic_expression_creation(self):
        """Test ArithmeticExpression creation."""
        location = SourceLocation(80, 25)
        arith_expr = ArithmeticExpression("+", location)

        assert arith_expr.expression_type == "ARITHMETIC"
        assert arith_expr.operator == "+"
        assert arith_expr.left_operand is None
        assert arith_expr.right_operand is None

    def test_set_left_operand_string(self):
        """Test setting left operand as string."""
        location = SourceLocation(1, 1)
        arith_expr = ArithmeticExpression("-", location)

        arith_expr.set_left_operand("WS-VALUE1")

        assert arith_expr.left_operand == "WS-VALUE1"
        # String operands should not be added as children
        assert len(arith_expr.children) == 0

    def test_set_left_operand_expression(self):
        """Test setting left operand as expression."""
        location = SourceLocation(1, 1)
        arith_expr = ArithmeticExpression("*", location)

        # Create nested expression
        nested_expr = ArithmeticExpression("+", SourceLocation(1, 10))
        nested_expr.set_left_operand("A")
        nested_expr.set_right_operand("B")

        arith_expr.set_left_operand(nested_expr)

        assert arith_expr.left_operand == nested_expr
        assert nested_expr in arith_expr.children

    def test_set_right_operand_string(self):
        """Test setting right operand as string."""
        location = SourceLocation(1, 1)
        arith_expr = ArithmeticExpression("/", location)

        arith_expr.set_right_operand("WS-DIVISOR")

        assert arith_expr.right_operand == "WS-DIVISOR"
        # String operands should not be added as children
        assert len(arith_expr.children) == 0

    def test_set_right_operand_expression(self):
        """Test setting right operand as expression."""
        location = SourceLocation(1, 1)
        arith_expr = ArithmeticExpression("**", location)  # Exponentiation

        # Create nested expression
        nested_expr = ArithmeticExpression("-", SourceLocation(1, 15))
        nested_expr.set_left_operand("X")
        nested_expr.set_right_operand("Y")

        arith_expr.set_right_operand(nested_expr)

        assert arith_expr.right_operand == nested_expr
        assert nested_expr in arith_expr.children

    def test_arithmetic_expression_to_dict_strings(self):
        """Test ArithmeticExpression to_dict with string operands."""
        location = SourceLocation(85, 30)
        arith_expr = ArithmeticExpression("+", location)

        arith_expr.set_left_operand("WS-TOTAL")
        arith_expr.set_right_operand("WS-INCREMENT")

        result = arith_expr.to_dict()

        # Check base expression properties
        assert result["node_type"] == "Expression"
        assert result["expression_type"] == "ARITHMETIC"

        # Check arithmetic-specific properties
        assert result["operator"] == "+"
        assert result["left_operand"] == "WS-TOTAL"
        assert result["right_operand"] == "WS-INCREMENT"

    def test_arithmetic_expression_to_dict_nested(self):
        """Test ArithmeticExpression to_dict with nested expressions."""
        location = SourceLocation(1, 1)
        arith_expr = ArithmeticExpression("*", location)

        # Create left nested expression
        left_expr = ArithmeticExpression("+", SourceLocation(1, 5))
        left_expr.set_left_operand("A")
        left_expr.set_right_operand("B")

        # Create right nested expression
        right_expr = ArithmeticExpression("-", SourceLocation(1, 15))
        right_expr.set_left_operand("C")
        right_expr.set_right_operand("D")

        arith_expr.set_left_operand(left_expr)
        arith_expr.set_right_operand(right_expr)

        result = arith_expr.to_dict()

        assert result["operator"] == "*"

        # Check left nested expression
        assert isinstance(result["left_operand"], dict)
        assert result["left_operand"]["operator"] == "+"
        assert result["left_operand"]["left_operand"] == "A"
        assert result["left_operand"]["right_operand"] == "B"

        # Check right nested expression
        assert isinstance(result["right_operand"], dict)
        assert result["right_operand"]["operator"] == "-"
        assert result["right_operand"]["left_operand"] == "C"
        assert result["right_operand"]["right_operand"] == "D"

    def test_arithmetic_expression_operators(self):
        """Test ArithmeticExpression with different operators."""
        operators = ["+", "-", "*", "/", "**"]

        for op in operators:
            location = SourceLocation(1, 1)
            arith_expr = ArithmeticExpression(op, location)

            assert arith_expr.operator == op
            assert arith_expr.expression_type == "ARITHMETIC"


class TestConditionalExpression:
    """Test the ConditionalExpression class."""

    def test_conditional_expression_creation(self):
        """Test ConditionalExpression creation."""
        location = SourceLocation(90, 12)
        cond_expr = ConditionalExpression("=", location)

        assert cond_expr.expression_type == "COMPARISON"
        assert cond_expr.operator == "="
        assert cond_expr.left_operand is None
        assert cond_expr.right_operand is None

    def test_expression_type(self):
        """Test the expression_type attribute."""
        location = SourceLocation(1, 1)
        cond_expr = ConditionalExpression(">", location)

        assert cond_expr.expression_type == "COMPARISON"

    def test_set_left_operand_string(self):
        """Test setting left operand as string."""
        location = SourceLocation(1, 1)
        cond_expr = ConditionalExpression("NOT =", location)

        cond_expr.set_left_operand("WS-STATUS")

        assert cond_expr.left_operand == "WS-STATUS"
        assert len(cond_expr.children) == 0

    def test_set_left_operand_expression(self):
        """Test setting left operand as expression."""
        location = SourceLocation(1, 1)
        cond_expr = ConditionalExpression("<", location)

        # Create nested arithmetic expression
        nested_expr = ArithmeticExpression("+", SourceLocation(1, 5))
        nested_expr.set_left_operand("X")
        nested_expr.set_right_operand("Y")

        cond_expr.set_left_operand(nested_expr)

        assert cond_expr.left_operand == nested_expr
        assert nested_expr in cond_expr.children

    def test_set_right_operand_string(self):
        """Test setting right operand as string."""
        location = SourceLocation(1, 1)
        cond_expr = ConditionalExpression(">=", location)

        cond_expr.set_right_operand("100")

        assert cond_expr.right_operand == "100"
        assert len(cond_expr.children) == 0

    def test_set_right_operand_expression(self):
        """Test setting right operand as expression."""
        location = SourceLocation(1, 1)
        cond_expr = ConditionalExpression("<=", location)

        # Create nested arithmetic expression
        nested_expr = ArithmeticExpression("*", SourceLocation(1, 10))
        nested_expr.set_left_operand("RATE")
        nested_expr.set_right_operand("FACTOR")

        cond_expr.set_right_operand(nested_expr)

        assert cond_expr.right_operand == nested_expr
        assert nested_expr in cond_expr.children

    def test_conditional_expression_to_dict_strings(self):
        """Test ConditionalExpression to_dict with string operands."""
        location = SourceLocation(95, 18)
        cond_expr = ConditionalExpression("=", location)

        cond_expr.set_left_operand("WS-CODE")
        cond_expr.set_right_operand("'SUCCESS'")

        result = cond_expr.to_dict()

        # Check base expression properties
        assert result["node_type"] == "Expression"
        assert result["expression_type"] == "COMPARISON"

        # Check conditional-specific properties
        assert result["operator"] == "="
        assert result["left_operand"] == "WS-CODE"
        assert result["right_operand"] == "'SUCCESS'"
        assert result["condition_type"] == "COMPARISON"

    def test_conditional_expression_to_dict_nested(self):
        """Test ConditionalExpression to_dict with nested expressions."""
        location = SourceLocation(1, 1)
        cond_expr = ConditionalExpression(">", location)

        # Create left nested expression
        left_expr = ArithmeticExpression("+", SourceLocation(1, 5))
        left_expr.set_left_operand("TOTAL")
        left_expr.set_right_operand("TAX")

        cond_expr.set_left_operand(left_expr)
        cond_expr.set_right_operand("BUDGET")

        result = cond_expr.to_dict()

        assert result["operator"] == ">"
        assert result["condition_type"] == "COMPARISON"

        # Check left nested expression
        assert isinstance(result["left_operand"], dict)
        assert result["left_operand"]["operator"] == "+"
        assert result["left_operand"]["left_operand"] == "TOTAL"
        assert result["left_operand"]["right_operand"] == "TAX"

        # Check right operand
        assert result["right_operand"] == "BUDGET"

    def test_conditional_expression_operators(self):
        """Test ConditionalExpression with different operators."""
        operators = [
            "=",
            "NOT =",
            "<",
            ">",
            "<=",
            ">=",
            "IS EQUAL TO",
            "IS GREATER THAN",
        ]

        for op in operators:
            location = SourceLocation(1, 1)
            cond_expr = ConditionalExpression(op, location)

            assert cond_expr.operator == op
            assert cond_expr.expression_type == "COMPARISON"


class TestLogicalExpression:
    """Test the LogicalExpression class."""

    def test_logical_expression_creation(self):
        """Test LogicalExpression creation."""
        location = SourceLocation(100, 8)
        logic_expr = LogicalExpression("AND", location)

        assert logic_expr.expression_type == "LOGICAL"
        assert logic_expr.operator == "AND"
        assert logic_expr.left_condition is None
        assert logic_expr.right_condition is None

    def test_set_left_condition(self):
        """Test setting the left condition."""
        location = SourceLocation(1, 1)
        logic_expr = LogicalExpression("OR", location)

        # Create a conditional expression
        left_cond = ConditionalExpression("=", SourceLocation(1, 5))
        left_cond.set_left_operand("A")
        left_cond.set_right_operand("1")

        logic_expr.set_left_condition(left_cond)

        assert logic_expr.left_condition == left_cond
        assert left_cond in logic_expr.children

    def test_set_right_condition(self):
        """Test setting the right condition."""
        location = SourceLocation(1, 1)
        logic_expr = LogicalExpression("AND", location)

        # Create a conditional expression
        right_cond = ConditionalExpression(">", SourceLocation(1, 15))
        right_cond.set_left_operand("B")
        right_cond.set_right_operand("0")

        logic_expr.set_right_condition(right_cond)

        assert logic_expr.right_condition == right_cond
        assert right_cond in logic_expr.children

    def test_logical_expression_to_dict(self):
        """Test LogicalExpression to_dict method."""
        location = SourceLocation(105, 22)
        logic_expr = LogicalExpression("AND", location)

        # Create left condition
        left_cond = ConditionalExpression("=", SourceLocation(1, 5))
        left_cond.set_left_operand("WS-FLAG1")
        left_cond.set_right_operand("'Y'")

        # Create right condition
        right_cond = ConditionalExpression(">", SourceLocation(1, 25))
        right_cond.set_left_operand("WS-COUNT")
        right_cond.set_right_operand("0")

        logic_expr.set_left_condition(left_cond)
        logic_expr.set_right_condition(right_cond)

        result = logic_expr.to_dict()

        # Check base expression properties
        assert result["node_type"] == "Expression"
        assert result["expression_type"] == "LOGICAL"

        # Check logical-specific properties
        assert result["operator"] == "AND"

        # Check left condition
        assert result["left_condition"] is not None
        assert result["left_condition"]["operator"] == "="
        assert result["left_condition"]["left_operand"] == "WS-FLAG1"
        assert result["left_condition"]["right_operand"] == "'Y'"

        # Check right condition
        assert result["right_condition"] is not None
        assert result["right_condition"]["operator"] == ">"
        assert result["right_condition"]["left_operand"] == "WS-COUNT"
        assert result["right_condition"]["right_operand"] == "0"

    def test_logical_expression_to_dict_null_conditions(self):
        """Test LogicalExpression to_dict with null conditions."""
        location = SourceLocation(1, 1)
        logic_expr = LogicalExpression("NOT", location)

        result = logic_expr.to_dict()

        assert result["operator"] == "NOT"
        assert result["left_condition"] is None
        assert result["right_condition"] is None

    def test_logical_expression_operators(self):
        """Test LogicalExpression with different operators."""
        operators = ["AND", "OR", "NOT"]

        for op in operators:
            location = SourceLocation(1, 1)
            logic_expr = LogicalExpression(op, location)

            assert logic_expr.operator == op
            assert logic_expr.expression_type == "LOGICAL"

    def test_nested_logical_expressions(self):
        """Test nested LogicalExpression structures."""
        location = SourceLocation(1, 1)

        # Create outer AND expression
        outer_expr = LogicalExpression("AND", location)

        # Create inner OR expression as left condition
        inner_or = LogicalExpression("OR", SourceLocation(1, 5))

        # Add conditions to inner OR
        cond1 = ConditionalExpression("=", SourceLocation(1, 10))
        cond1.set_left_operand("X")
        cond1.set_right_operand("1")

        cond2 = ConditionalExpression("=", SourceLocation(1, 20))
        cond2.set_left_operand("Y")
        cond2.set_right_operand("2")

        inner_or.set_left_condition(cond1)
        inner_or.set_right_condition(cond2)

        # Create simple condition as right condition
        cond3 = ConditionalExpression(">", SourceLocation(1, 30))
        cond3.set_left_operand("Z")
        cond3.set_right_operand("0")

        outer_expr.set_left_condition(inner_or)
        outer_expr.set_right_condition(cond3)

        # Test serialization
        result = outer_expr.to_dict()

        assert result["operator"] == "AND"

        # Check nested OR in left condition
        left_cond = result["left_condition"]
        assert left_cond["operator"] == "OR"
        assert left_cond["left_condition"]["left_operand"] == "X"
        assert left_cond["right_condition"]["left_operand"] == "Y"

        # Check simple condition in right
        right_cond = result["right_condition"]
        assert right_cond["operator"] == ">"
        assert right_cond["left_operand"] == "Z"


class TestFunctionCall:
    """Test the FunctionCall class."""

    def test_function_call_creation(self):
        """Test FunctionCall creation."""
        location = SourceLocation(110, 16)
        func_call = FunctionCall("LENGTH", location)

        assert func_call.expression_type == "FUNCTION"
        assert func_call.function_name == "LENGTH"
        assert func_call.function_type == "INTRINSIC"
        assert func_call.arguments == []

    def test_add_argument_string(self):
        """Test adding string argument."""
        location = SourceLocation(1, 1)
        func_call = FunctionCall("NUMVAL", location)

        func_call.add_argument("WS-NUMERIC-STRING")

        assert func_call.arguments == ["WS-NUMERIC-STRING"]
        assert len(func_call.children) == 0

    def test_add_argument_expression(self):
        """Test adding expression argument."""
        location = SourceLocation(1, 1)
        func_call = FunctionCall("MAX", location)

        # Create arithmetic expression as argument
        expr_arg = ArithmeticExpression("+", SourceLocation(1, 10))
        expr_arg.set_left_operand("A")
        expr_arg.set_right_operand("B")

        func_call.add_argument(expr_arg)

        assert func_call.arguments == [expr_arg]
        assert expr_arg in func_call.children

    def test_add_argument_multiple(self):
        """Test adding multiple arguments."""
        location = SourceLocation(1, 1)
        func_call = FunctionCall("SUBSTR", location)

        func_call.add_argument("WS-STRING")
        func_call.add_argument("START-POS")
        func_call.add_argument("LENGTH-VAL")

        expected_args = ["WS-STRING", "START-POS", "LENGTH-VAL"]
        assert func_call.arguments == expected_args

    def test_add_argument_mixed_types(self):
        """Test adding mixed string and expression arguments."""
        location = SourceLocation(1, 1)
        func_call = FunctionCall("COMPUTE-HASH", location)

        # Add string argument
        func_call.add_argument("WS-INPUT-DATA")

        # Add expression argument
        arith_expr = ArithmeticExpression("*", SourceLocation(1, 15))
        arith_expr.set_left_operand("SEED")
        arith_expr.set_right_operand("PRIME")
        func_call.add_argument(arith_expr)

        # Add another string argument
        func_call.add_argument("WS-SALT")

        assert len(func_call.arguments) == 3
        assert func_call.arguments[0] == "WS-INPUT-DATA"
        assert func_call.arguments[1] == arith_expr
        assert func_call.arguments[2] == "WS-SALT"

        # Only expression should be in children
        assert len(func_call.children) == 1
        assert arith_expr in func_call.children

    def test_function_call_to_dict_mixed_arguments(self):
        """Test FunctionCall to_dict with mixed argument types."""
        location = SourceLocation(1, 1)
        func_call = FunctionCall("FORMAT-TEXT", location)

        # Add string argument
        func_call.add_argument("WS-TEMPLATE")

        # Add expression argument
        concat_expr = ArithmeticExpression("+", SourceLocation(1, 15))
        concat_expr.set_left_operand("FIRST-NAME")
        concat_expr.set_right_operand("LAST-NAME")
        func_call.add_argument(concat_expr)

        # Add another string argument
        func_call.add_argument("WS-SEPARATOR")

        result = func_call.to_dict()

        assert len(result["arguments"]) == 3
        assert result["arguments"][0] == "WS-TEMPLATE"
        assert isinstance(result["arguments"][1], dict)
        assert result["arguments"][2] == "WS-SEPARATOR"

    def test_function_call_no_arguments(self):
        """Test FunctionCall with no arguments."""
        location = SourceLocation(1, 1)
        func_call = FunctionCall("CURRENT-DATE", location)

        result = func_call.to_dict()

        assert result["function_name"] == "CURRENT-DATE"
        assert result["arguments"] == []
