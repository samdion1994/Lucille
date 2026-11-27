"""Statement AST nodes: COMPUTE, CALL and SELECT."""

from lucille.cobol.models.ast_base import SourceLocation
from lucille.cobol.models.statements import (
    ArithmeticExpression,
    CallStatement,
    ComputeStatement,
    SelectStatement,
)


class TestComputeStatement:
    """Test the ComputeStatement class."""

    def test_compute_statement_creation(self):
        """Test ComputeStatement creation."""
        location = SourceLocation(40, 12)
        compute_stmt = ComputeStatement(location)

        assert compute_stmt.statement_type == "COMPUTE"
        assert compute_stmt.targets == []
        assert compute_stmt.expression is None
        assert compute_stmt.operands == []

    def test_add_target_single(self):
        """Test adding a single target variable."""
        location = SourceLocation(1, 1)
        compute_stmt = ComputeStatement(location)

        compute_stmt.add_target("WS-RESULT")

        assert compute_stmt.targets == ["WS-RESULT"]
        assert "WS-RESULT" in compute_stmt.operands

    def test_add_target_multiple(self):
        """Test adding multiple target variables."""
        location = SourceLocation(1, 1)
        compute_stmt = ComputeStatement(location)

        compute_stmt.add_target("WS-TOTAL")
        compute_stmt.add_target("WS-AVERAGE")
        compute_stmt.add_target("WS-COUNT")

        expected_targets = ["WS-TOTAL", "WS-AVERAGE", "WS-COUNT"]
        assert compute_stmt.targets == expected_targets

        # All should be in operands
        for target in expected_targets:
            assert target in compute_stmt.operands

    def test_add_target_already_in_operands(self):
        """Test adding target when already in operands."""
        location = SourceLocation(1, 1)
        compute_stmt = ComputeStatement(location)

        # Add to operands first
        compute_stmt.add_operand("WS-CALC-RESULT")

        # Then add as target
        compute_stmt.add_target("WS-CALC-RESULT")

        assert "WS-CALC-RESULT" in compute_stmt.targets
        # Should not duplicate in operands
        assert compute_stmt.operands.count("WS-CALC-RESULT") == 1

    def test_set_expression(self):
        """Test setting the arithmetic expression."""
        location = SourceLocation(1, 1)
        compute_stmt = ComputeStatement(location)

        # Create an arithmetic expression
        expr_location = SourceLocation(1, 25)
        expression = ArithmeticExpression("+", expr_location)
        expression.set_left_operand("WS-VALUE1")
        expression.set_right_operand("WS-VALUE2")

        compute_stmt.set_expression(expression)

        assert compute_stmt.expression == expression
        assert expression in compute_stmt.children

    def test_compute_statement_to_dict(self):
        """Test ComputeStatement to_dict method."""
        location = SourceLocation(45, 16)
        compute_stmt = ComputeStatement(location)

        # Add targets
        compute_stmt.add_target("WS-RESULT1")
        compute_stmt.add_target("WS-RESULT2")

        # Create and add expression
        expression = ArithmeticExpression("*", SourceLocation(1, 30))
        expression.set_left_operand("WS-BASE")
        expression.set_right_operand("WS-RATE")
        compute_stmt.set_expression(expression)

        result = compute_stmt.to_dict()

        # Check base statement properties
        assert result["node_type"] == "Statement"
        assert result["statement_type"] == "COMPUTE"
        assert result["operands"] == ["WS-RESULT1", "WS-RESULT2"]

        # Check COMPUTE-specific properties
        assert result["targets"] == ["WS-RESULT1", "WS-RESULT2"]
        assert result["expression"] is not None
        assert result["expression"]["operator"] == "*"
        assert result["expression"]["left_operand"] == "WS-BASE"
        assert result["expression"]["right_operand"] == "WS-RATE"

    def test_compute_statement_no_expression(self):
        """Test ComputeStatement to_dict with no expression."""
        location = SourceLocation(1, 1)
        compute_stmt = ComputeStatement(location)

        compute_stmt.add_target("WS-TARGET")

        result = compute_stmt.to_dict()
        assert result["targets"] == ["WS-TARGET"]
        assert result["expression"] is None


class TestCallStatement:
    """Test the CallStatement class."""

    def test_call_statement_creation(self):
        """Test CallStatement creation."""
        location = SourceLocation(50, 20)
        call_stmt = CallStatement(location)

        assert call_stmt.statement_type == "CALL"
        assert call_stmt.called_program is None
        assert call_stmt.using_parameters == []
        assert call_stmt.giving_parameter is None
        assert call_stmt.on_overflow is None
        assert call_stmt.on_exception is None
        assert call_stmt.operands == []

    def test_set_called_program(self):
        """Test setting the called program name."""
        location = SourceLocation(1, 1)
        call_stmt = CallStatement(location)

        call_stmt.set_called_program("SUBPROGRAM1")

        assert call_stmt.called_program == "SUBPROGRAM1"
        assert "SUBPROGRAM1" in call_stmt.operands
        assert call_stmt.operands[0] == "SUBPROGRAM1"

    def test_set_called_program_already_in_operands(self):
        """Test setting called program when already in operands."""
        location = SourceLocation(1, 1)
        call_stmt = CallStatement(location)

        # Add to operands first
        call_stmt.add_operand("MATHLIB")

        # Then set as called program
        call_stmt.set_called_program("MATHLIB")

        assert call_stmt.called_program == "MATHLIB"
        # Should not duplicate in operands
        assert call_stmt.operands.count("MATHLIB") == 1

    def test_add_using_parameter_single(self):
        """Test adding a single USING parameter."""
        location = SourceLocation(1, 1)
        call_stmt = CallStatement(location)

        call_stmt.add_using_parameter("WS-INPUT-DATA")

        assert len(call_stmt.using_parameters) == 1
        assert call_stmt.using_parameters[0].name == "WS-INPUT-DATA"
        assert call_stmt.using_parameters[0].passing_mode == "REFERENCE"
        assert "WS-INPUT-DATA" in call_stmt.operands

    def test_add_using_parameter_multiple(self):
        """Test adding multiple USING parameters."""
        location = SourceLocation(1, 1)
        call_stmt = CallStatement(location)

        call_stmt.add_using_parameter("WS-PARAM1")
        call_stmt.add_using_parameter("WS-PARAM2")
        call_stmt.add_using_parameter("WS-PARAM3")

        expected_params = ["WS-PARAM1", "WS-PARAM2", "WS-PARAM3"]
        assert len(call_stmt.using_parameters) == 3
        for i, param_name in enumerate(expected_params):
            assert call_stmt.using_parameters[i].name == param_name
            assert call_stmt.using_parameters[i].passing_mode == "REFERENCE"

        # All should be in operands
        for param in expected_params:
            assert param in call_stmt.operands

    def test_add_using_parameter_already_in_operands(self):
        """Test adding USING parameter when already in operands."""
        location = SourceLocation(1, 1)
        call_stmt = CallStatement(location)

        # Add to operands first
        call_stmt.add_operand("WS-SHARED-PARAM")

        # Then add as using parameter
        call_stmt.add_using_parameter("WS-SHARED-PARAM")

        assert len(call_stmt.using_parameters) == 1
        assert call_stmt.using_parameters[0].name == "WS-SHARED-PARAM"
        # Should not duplicate in operands
        assert call_stmt.operands.count("WS-SHARED-PARAM") == 1

    def test_set_giving_parameter(self):
        """Test setting the GIVING parameter."""
        location = SourceLocation(1, 1)
        call_stmt = CallStatement(location)

        call_stmt.set_giving_parameter("WS-RETURN-CODE")

        assert call_stmt.giving_parameter == "WS-RETURN-CODE"
        assert "WS-RETURN-CODE" in call_stmt.operands

    def test_set_giving_parameter_already_in_operands(self):
        """Test setting GIVING parameter when already in operands."""
        location = SourceLocation(1, 1)
        call_stmt = CallStatement(location)

        # Add to operands first
        call_stmt.add_operand("WS-RESULT")

        # Then set as giving parameter
        call_stmt.set_giving_parameter("WS-RESULT")

        assert call_stmt.giving_parameter == "WS-RESULT"
        # Should not duplicate in operands
        assert call_stmt.operands.count("WS-RESULT") == 1

    def test_call_statement_to_dict(self):
        """Test CallStatement to_dict method."""
        location = SourceLocation(55, 24)
        call_stmt = CallStatement(location)

        call_stmt.set_called_program("CALCULATETAX")
        call_stmt.add_using_parameter("WS-SALARY")
        call_stmt.add_using_parameter("WS-DEDUCTIONS")
        call_stmt.set_giving_parameter("WS-TAX-AMOUNT")

        result = call_stmt.to_dict()

        # Check base statement properties
        assert result["node_type"] == "Statement"
        assert result["statement_type"] == "CALL"
        expected_operands = [
            "CALCULATETAX",
            "WS-SALARY",
            "WS-DEDUCTIONS",
            "WS-TAX-AMOUNT",
        ]
        assert result["operands"] == expected_operands

        # Check CALL-specific properties
        assert result["called_program"] == "CALCULATETAX"
        assert len(result["using_parameters"]) == 2
        assert result["using_parameters"][0]["name"] == "WS-SALARY"
        assert result["using_parameters"][0]["mode"] == "REFERENCE"
        assert result["using_parameters"][1]["name"] == "WS-DEDUCTIONS"
        assert result["using_parameters"][1]["mode"] == "REFERENCE"
        assert result["giving_parameter"] == "WS-TAX-AMOUNT"

    def test_call_statement_minimal(self):
        """Test CallStatement with minimal configuration."""
        location = SourceLocation(1, 1)
        call_stmt = CallStatement(location)

        call_stmt.set_called_program("UTILITY")

        result = call_stmt.to_dict()
        assert result["called_program"] == "UTILITY"
        assert result["using_parameters"] == []
        assert result["giving_parameter"] is None

    def test_set_called_program_static(self):
        """Test setting a static called program (literal)."""
        location = SourceLocation(1, 1)
        call_stmt = CallStatement(location)

        call_stmt.set_called_program('"SUBPROG"', is_dynamic=False)

        assert call_stmt.called_program == '"SUBPROG"'
        assert not call_stmt.is_dynamic
        assert call_stmt.possible_values == []

    def test_set_called_program_dynamic(self):
        """Test setting a dynamic called program (variable)."""
        location = SourceLocation(1, 1)
        call_stmt = CallStatement(location)

        call_stmt.set_called_program("WS-PROGRAM-NAME", is_dynamic=True)

        assert call_stmt.called_program == "WS-PROGRAM-NAME"
        assert call_stmt.is_dynamic
        assert call_stmt.possible_values == []  # Empty until analyzed

    def test_set_possible_values(self):
        """Test setting all possible values at once."""
        location = SourceLocation(1, 1)
        call_stmt = CallStatement(location)

        call_stmt.set_called_program("WS-PROG", is_dynamic=True)
        call_stmt.set_possible_values(["PROG-A", "PROG-B", "PROG-C"])

        assert len(call_stmt.possible_values) == 3
        assert "PROG-A" in call_stmt.possible_values
        assert "PROG-B" in call_stmt.possible_values
        assert "PROG-C" in call_stmt.possible_values

    def test_to_dict_static_call(self):
        """Test to_dict for static CALL statement."""
        location = SourceLocation(1, 1)
        call_stmt = CallStatement(location)

        call_stmt.set_called_program('"STATIC-PROG"', is_dynamic=False)

        result = call_stmt.to_dict()

        assert not result["is_dynamic"]
        assert result["possible_values"] == []


class TestSelectStatement:
    """Test the SelectStatement class."""

    def test_select_statement_creation(self):
        """Test SelectStatement creation."""
        location = SourceLocation(60, 4)
        select_stmt = SelectStatement(location)

        assert select_stmt.statement_type == "SELECT"
        assert select_stmt.file_name is None
        assert select_stmt.assign_to is None
        assert select_stmt.organization is None
        assert select_stmt.access_mode is None
        assert select_stmt.file_status is None
        assert select_stmt.operands == []

    def test_set_file_name(self):
        """Test setting the file name."""
        location = SourceLocation(1, 1)
        select_stmt = SelectStatement(location)

        select_stmt.set_file_name("CUSTOMER-FILE")

        assert select_stmt.file_name == "CUSTOMER-FILE"
        assert "CUSTOMER-FILE" in select_stmt.operands
        assert select_stmt.operands[0] == "CUSTOMER-FILE"

    def test_set_file_name_already_in_operands(self):
        """Test setting file name when already in operands."""
        location = SourceLocation(1, 1)
        select_stmt = SelectStatement(location)

        # Add to operands first
        select_stmt.add_operand("INPUT-FILE")

        # Then set as file name
        select_stmt.set_file_name("INPUT-FILE")

        assert select_stmt.file_name == "INPUT-FILE"
        # Should not duplicate in operands
        assert select_stmt.operands.count("INPUT-FILE") == 1

    def test_set_assign_to(self):
        """Test setting the ASSIGN TO clause."""
        location = SourceLocation(1, 1)
        select_stmt = SelectStatement(location)

        select_stmt.set_assign_to("DISK")

        assert select_stmt.assign_to == "DISK"
        assert "DISK" in select_stmt.operands

    def test_set_assign_to_already_in_operands(self):
        """Test setting ASSIGN TO when already in operands."""
        location = SourceLocation(1, 1)
        select_stmt = SelectStatement(location)

        # Add to operands first
        select_stmt.add_operand("TAPE")

        # Then set as assign to
        select_stmt.set_assign_to("TAPE")

        assert select_stmt.assign_to == "TAPE"
        # Should not duplicate in operands
        assert select_stmt.operands.count("TAPE") == 1

    def test_set_organization(self):
        """Test setting the ORGANIZATION clause."""
        location = SourceLocation(1, 1)
        select_stmt = SelectStatement(location)

        select_stmt.set_organization("INDEXED")

        assert select_stmt.organization == "INDEXED"

    def test_set_access_mode(self):
        """Test setting the ACCESS MODE clause."""
        location = SourceLocation(1, 1)
        select_stmt = SelectStatement(location)

        select_stmt.set_access_mode("SEQUENTIAL")

        assert select_stmt.access_mode == "SEQUENTIAL"

    def test_set_file_status(self):
        """Test setting the FILE STATUS clause."""
        location = SourceLocation(1, 1)
        select_stmt = SelectStatement(location)

        select_stmt.set_file_status("WS-FILE-STATUS")

        assert select_stmt.file_status == "WS-FILE-STATUS"

    def test_select_statement_to_dict(self):
        """Test SelectStatement to_dict method."""
        location = SourceLocation(65, 8)
        select_stmt = SelectStatement(location)

        select_stmt.set_file_name("TRANSACTION-FILE")
        select_stmt.set_assign_to("VSAM-KSDS")
        select_stmt.set_organization("INDEXED")
        select_stmt.set_access_mode("DYNAMIC")
        select_stmt.set_file_status("WS-TRANS-STATUS")

        result = select_stmt.to_dict()

        # Check base statement properties
        assert result["node_type"] == "Statement"
        assert result["statement_type"] == "SELECT"
        assert result["operands"] == ["TRANSACTION-FILE", "VSAM-KSDS"]

        # Check SELECT-specific properties
        assert result["file_name"] == "TRANSACTION-FILE"
        assert result["assign_to"] == "VSAM-KSDS"
        assert result["organization"] == "INDEXED"
        assert result["access_mode"] == "DYNAMIC"
        assert result["file_status"] == "WS-TRANS-STATUS"

    def test_select_statement_minimal(self):
        """Test SelectStatement with minimal configuration."""
        location = SourceLocation(1, 1)
        select_stmt = SelectStatement(location)

        select_stmt.set_file_name("SIMPLE-FILE")

        result = select_stmt.to_dict()
        assert result["file_name"] == "SIMPLE-FILE"
        assert result["assign_to"] is None
        assert result["organization"] is None
        assert result["access_mode"] is None
        assert result["file_status"] is None
