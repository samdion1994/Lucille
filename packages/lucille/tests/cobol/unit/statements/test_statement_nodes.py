"""Statement AST nodes: CobolStatement, MOVE, DISPLAY and PERFORM."""

import pytest

from lucille.cobol.models.ast_base import ASTNode, SourceLocation
from lucille.cobol.models.statements import (
    CobolStatement,
    ConditionalExpression,
    DisplayStatement,
    MoveStatement,
    PerformStatement,
)


class TestCobolStatement:
    """Test the CobolStatement base class."""

    def test_cobol_statement_creation_basic(self):
        """Test basic CobolStatement creation."""
        location = SourceLocation(1, 1)
        stmt = CobolStatement("TEST", location)

        assert stmt.statement_type == "TEST"
        assert stmt.node_type == "Statement"
        assert stmt.location == location
        assert stmt.operands == []
        assert isinstance(stmt.operands, list)

    def test_add_operand_single(self):
        """Test adding a single operand."""
        location = SourceLocation(1, 1)
        stmt = CobolStatement("MOVE", location)

        stmt.add_operand("WS-VARIABLE")
        assert stmt.operands == ["WS-VARIABLE"]

    def test_add_operand_multiple(self):
        """Test adding multiple operands."""
        location = SourceLocation(1, 1)
        stmt = CobolStatement("DISPLAY", location)

        stmt.add_operand("WS-VAR1")
        stmt.add_operand("WS-VAR2")
        stmt.add_operand("WS-VAR3")

        assert stmt.operands == ["WS-VAR1", "WS-VAR2", "WS-VAR3"]
        assert len(stmt.operands) == 3

    def test_cobol_statement_to_dict(self):
        """Test CobolStatement to_dict method."""
        location = SourceLocation(5, 10)
        stmt = CobolStatement("COMPUTE", location)
        stmt.add_operand("RESULT")

        result = stmt.to_dict()

        assert result["node_type"] == "Statement"
        assert result["statement_type"] == "COMPUTE"
        assert result["operands"] == ["RESULT"]
        assert "location" in result
        assert "metadata" in result

        # Verify location structure
        assert result["location"]["line"] == 5
        assert result["location"]["column"] == 10

    def test_cobol_statement_inheritance(self):
        """Test CobolStatement inheritance from ASTNode."""
        location = SourceLocation(1, 1)
        stmt = CobolStatement("IF", location)

        # Should inherit ASTNode methods
        assert isinstance(stmt, ASTNode)
        assert hasattr(stmt, "children")
        assert hasattr(stmt, "add_child")
        assert hasattr(stmt, "location")
        assert hasattr(stmt, "_metadata")


class TestMoveStatement:
    """Test the MoveStatement class."""

    def test_move_statement_creation(self):
        """Test MoveStatement creation."""
        location = SourceLocation(10, 5)
        move_stmt = MoveStatement(location)

        assert move_stmt.statement_type == "MOVE"
        assert move_stmt.source is None
        assert move_stmt.targets == []
        assert move_stmt.is_corresponding is False
        assert move_stmt.operands == []

    def test_set_source(self):
        """Test setting the source operand."""
        location = SourceLocation(1, 1)
        move_stmt = MoveStatement(location)

        move_stmt.set_source("WS-SOURCE-VAR")

        assert move_stmt.source == "WS-SOURCE-VAR"
        assert "WS-SOURCE-VAR" in move_stmt.operands
        assert move_stmt.operands[0] == "WS-SOURCE-VAR"

    def test_set_source_already_in_operands(self):
        """Test setting source when already in operands list."""
        location = SourceLocation(1, 1)
        move_stmt = MoveStatement(location)

        # Add to operands first
        move_stmt.add_operand("WS-SOURCE-VAR")

        # Then set as source
        move_stmt.set_source("WS-SOURCE-VAR")

        assert move_stmt.source == "WS-SOURCE-VAR"
        # Should not duplicate in operands
        assert move_stmt.operands.count("WS-SOURCE-VAR") == 1

    def test_add_target_single(self):
        """Test adding a single target."""
        location = SourceLocation(1, 1)
        move_stmt = MoveStatement(location)

        move_stmt.add_target("WS-TARGET-VAR")

        assert move_stmt.targets == ["WS-TARGET-VAR"]
        assert "WS-TARGET-VAR" in move_stmt.operands

    def test_add_target_multiple(self):
        """Test adding multiple targets."""
        location = SourceLocation(1, 1)
        move_stmt = MoveStatement(location)

        move_stmt.add_target("WS-TARGET1")
        move_stmt.add_target("WS-TARGET2")
        move_stmt.add_target("WS-TARGET3")

        assert move_stmt.targets == ["WS-TARGET1", "WS-TARGET2", "WS-TARGET3"]
        assert len(move_stmt.targets) == 3

        # All should be in operands
        assert "WS-TARGET1" in move_stmt.operands
        assert "WS-TARGET2" in move_stmt.operands
        assert "WS-TARGET3" in move_stmt.operands

    def test_add_target_already_in_operands(self):
        """Test adding target when already in operands list."""
        location = SourceLocation(1, 1)
        move_stmt = MoveStatement(location)

        # Add to operands first
        move_stmt.add_operand("WS-TARGET-VAR")

        # Then add as target
        move_stmt.add_target("WS-TARGET-VAR")

        assert "WS-TARGET-VAR" in move_stmt.targets
        # Should not duplicate in operands
        assert move_stmt.operands.count("WS-TARGET-VAR") == 1

    def test_set_corresponding_default(self):
        """Test setting CORRESPONDING clause with default value."""
        location = SourceLocation(1, 1)
        move_stmt = MoveStatement(location)

        move_stmt.set_corresponding()

        assert move_stmt.is_corresponding is True

    def test_set_corresponding_explicit_true(self):
        """Test setting CORRESPONDING clause explicitly to True."""
        location = SourceLocation(1, 1)
        move_stmt = MoveStatement(location)

        move_stmt.set_corresponding(True)

        assert move_stmt.is_corresponding is True

    def test_set_corresponding_explicit_false(self):
        """Test setting CORRESPONDING clause explicitly to False."""
        location = SourceLocation(1, 1)
        move_stmt = MoveStatement(location)

        # Set to True first
        move_stmt.set_corresponding(True)
        assert move_stmt.is_corresponding is True

        # Then set to False
        move_stmt.set_corresponding(False)
        assert move_stmt.is_corresponding is False

    def test_move_statement_to_dict(self):
        """Test MoveStatement to_dict method."""
        location = SourceLocation(15, 20)
        move_stmt = MoveStatement(location)

        move_stmt.set_source("WS-INPUT")
        move_stmt.add_target("WS-OUTPUT1")
        move_stmt.add_target("WS-OUTPUT2")
        move_stmt.set_corresponding(True)

        result = move_stmt.to_dict()

        # Check base statement properties
        assert result["node_type"] == "Statement"
        assert result["statement_type"] == "MOVE"
        assert result["operands"] == ["WS-INPUT", "WS-OUTPUT1", "WS-OUTPUT2"]

        # Check MOVE-specific properties
        assert result["source"] == "WS-INPUT"
        assert result["targets"] == ["WS-OUTPUT1", "WS-OUTPUT2"]
        assert result["is_corresponding"] is True

        # Check location
        assert result["location"]["line"] == 15
        assert result["location"]["column"] == 20

    def test_move_statement_complete_workflow(self):
        """Test complete MoveStatement workflow."""
        location = SourceLocation(1, 1)
        move_stmt = MoveStatement(location)

        # Build a complete MOVE statement
        move_stmt.set_source("ZEROS")
        move_stmt.add_target("WS-COUNTER")
        move_stmt.add_target("WS-TOTAL")
        move_stmt.set_corresponding(False)

        # Verify complete state
        assert move_stmt.source == "ZEROS"
        assert move_stmt.targets == ["WS-COUNTER", "WS-TOTAL"]
        assert move_stmt.is_corresponding is False
        assert len(move_stmt.operands) == 3

        # Verify serialization includes everything
        result = move_stmt.to_dict()
        assert result["source"] == "ZEROS"
        assert len(result["targets"]) == 2
        assert result["is_corresponding"] is False


class TestDisplayStatement:
    """Test the DisplayStatement class."""

    def test_display_statement_creation(self):
        """Test DisplayStatement creation."""
        location = SourceLocation(20, 8)
        display_stmt = DisplayStatement(location)

        assert display_stmt.statement_type == "DISPLAY"
        assert display_stmt.display_items == []
        assert display_stmt.output_device is None
        assert display_stmt.operands == []

    def test_add_display_item_single(self):
        """Test adding a single display item."""
        location = SourceLocation(1, 1)
        display_stmt = DisplayStatement(location)

        display_stmt.add_display_item("WS-MESSAGE")

        assert display_stmt.display_items == ["WS-MESSAGE"]
        assert "WS-MESSAGE" in display_stmt.operands

    def test_add_display_item_multiple(self):
        """Test adding multiple display items."""
        location = SourceLocation(1, 1)
        display_stmt = DisplayStatement(location)

        display_stmt.add_display_item("WS-HEADER")
        display_stmt.add_display_item("WS-DATA")
        display_stmt.add_display_item("WS-FOOTER")

        expected_items = ["WS-HEADER", "WS-DATA", "WS-FOOTER"]
        assert display_stmt.display_items == expected_items
        assert len(display_stmt.display_items) == 3

        # All should be in operands
        for item in expected_items:
            assert item in display_stmt.operands

    def test_set_output_device(self):
        """Test setting the output device (UPON clause)."""
        location = SourceLocation(1, 1)
        display_stmt = DisplayStatement(location)

        display_stmt.set_output_device("CONSOLE")

        assert display_stmt.output_device == "CONSOLE"

    def test_set_output_device_update(self):
        """Test updating the output device."""
        location = SourceLocation(1, 1)
        display_stmt = DisplayStatement(location)

        # Set initial device
        display_stmt.set_output_device("PRINTER")
        assert display_stmt.output_device == "PRINTER"

        # Update to different device
        display_stmt.set_output_device("SYSOUT")
        assert display_stmt.output_device == "SYSOUT"

    def test_display_statement_to_dict(self):
        """Test DisplayStatement to_dict method."""
        location = SourceLocation(25, 12)
        display_stmt = DisplayStatement(location)

        display_stmt.add_display_item("'Hello World'")
        display_stmt.add_display_item("WS-NAME")
        display_stmt.set_output_device("CONSOLE")

        result = display_stmt.to_dict()

        # Check base statement properties
        assert result["node_type"] == "Statement"
        assert result["statement_type"] == "DISPLAY"
        assert result["operands"] == ["'Hello World'", "WS-NAME"]

        # Check DISPLAY-specific properties
        assert result["display_items"] == ["'Hello World'", "WS-NAME"]
        assert result["output_device"] == "CONSOLE"

        # Check location
        assert result["location"]["line"] == 25
        assert result["location"]["column"] == 12

    def test_display_statement_no_output_device(self):
        """Test DisplayStatement without output device."""
        location = SourceLocation(1, 1)
        display_stmt = DisplayStatement(location)

        display_stmt.add_display_item("WS-SIMPLE-MSG")

        result = display_stmt.to_dict()
        assert result["display_items"] == ["WS-SIMPLE-MSG"]
        assert result["output_device"] is None


class TestPerformStatement:
    """Test the PerformStatement class."""

    def test_perform_statement_creation(self):
        """Test PerformStatement creation."""
        location = SourceLocation(30, 4)
        perform_stmt = PerformStatement(location)

        assert perform_stmt.statement_type == "PERFORM"
        assert perform_stmt.target_paragraph is None
        assert perform_stmt.perform_type == "SIMPLE"
        assert perform_stmt.times_count is None
        assert perform_stmt.until_condition is None
        assert perform_stmt.varying_clause is None

    def test_set_target_paragraph(self):
        """Test setting the target paragraph."""
        location = SourceLocation(1, 1)
        perform_stmt = PerformStatement(location)

        perform_stmt.set_target_paragraph("CALC-TOTALS")

        assert perform_stmt.target_paragraph == "CALC-TOTALS"
        assert "CALC-TOTALS" in perform_stmt.operands
        assert perform_stmt.operands[0] == "CALC-TOTALS"

    def test_set_target_paragraph_already_in_operands(self):
        """Test setting target paragraph when already in operands."""
        location = SourceLocation(1, 1)
        perform_stmt = PerformStatement(location)

        # Add to operands first
        perform_stmt.add_operand("PROCESS-DATA")

        # Then set as target paragraph
        perform_stmt.set_target_paragraph("PROCESS-DATA")

        assert perform_stmt.target_paragraph == "PROCESS-DATA"
        # Should not duplicate in operands
        assert perform_stmt.operands.count("PROCESS-DATA") == 1

    def test_set_times_clause(self):
        """Test setting TIMES clause."""
        location = SourceLocation(1, 1)
        perform_stmt = PerformStatement(location)

        perform_stmt.set_times_clause(10)

        assert perform_stmt.perform_type == "TIMES"
        assert perform_stmt.times_count == 10

    def test_set_until_clause(self):
        """Test setting UNTIL clause."""
        location = SourceLocation(1, 1)
        perform_stmt = PerformStatement(location)

        # Create a mock condition expression
        condition_location = SourceLocation(1, 20)
        condition = ConditionalExpression("=", condition_location)
        condition.set_left_operand("WS-COUNTER")
        condition.set_right_operand("100")

        perform_stmt.set_until_clause(condition)

        assert perform_stmt.perform_type == "UNTIL"
        assert perform_stmt.until_condition == condition
        assert condition in perform_stmt.children

    def test_set_varying_clause(self):
        """Test setting VARYING clause."""
        location = SourceLocation(1, 1)
        perform_stmt = PerformStatement(location)

        # Create condition for VARYING
        condition_location = SourceLocation(1, 50)
        condition = ConditionalExpression(">", condition_location)
        condition.set_left_operand("I")
        condition.set_right_operand("10")

        perform_stmt.set_varying_clause("I", "1", "1", condition)

        assert perform_stmt.perform_type == "VARYING"
        assert perform_stmt.varying_clause is not None
        assert perform_stmt.varying_clause["variable"] == "I"
        assert perform_stmt.varying_clause["from_value"] == "1"
        assert perform_stmt.varying_clause["by_value"] == "1"
        assert perform_stmt.until_condition == condition
        assert condition in perform_stmt.children

    def test_perform_statement_to_dict_simple(self):
        """Test PerformStatement to_dict for simple PERFORM."""
        location = SourceLocation(35, 8)
        perform_stmt = PerformStatement(location)

        perform_stmt.set_target_paragraph("CALCULATE-INTEREST")

        result = perform_stmt.to_dict()

        # Check base statement properties
        assert result["node_type"] == "Statement"
        assert result["statement_type"] == "PERFORM"
        assert result["operands"] == ["CALCULATE-INTEREST"]

        # Check PERFORM-specific properties
        assert result["target_paragraph"] == "CALCULATE-INTEREST"
        assert result["perform_type"] == "SIMPLE"
        assert result["times_count"] is None
        assert result["until_condition"] is None
        assert result["varying_clause"] is None

    def test_perform_statement_to_dict_times(self):
        """Test PerformStatement to_dict for TIMES variant."""
        location = SourceLocation(1, 1)
        perform_stmt = PerformStatement(location)

        perform_stmt.set_target_paragraph("READ-RECORD")
        perform_stmt.set_times_clause(5)

        result = perform_stmt.to_dict()

        assert result["perform_type"] == "TIMES"
        assert result["times_count"] == 5
        assert result["target_paragraph"] == "READ-RECORD"

    def test_perform_statement_to_dict_until(self):
        """Test PerformStatement to_dict for UNTIL variant."""
        location = SourceLocation(1, 1)
        perform_stmt = PerformStatement(location)

        # Create condition
        condition = ConditionalExpression("=", SourceLocation(1, 30))
        condition.set_left_operand("WS-EOF")
        condition.set_right_operand("'Y'")

        perform_stmt.set_target_paragraph("PROCESS-RECORD")
        perform_stmt.set_until_clause(condition)

        result = perform_stmt.to_dict()

        assert result["perform_type"] == "UNTIL"
        assert result["until_condition"] is not None
        assert result["until_condition"]["operator"] == "="
        assert result["until_condition"]["left_operand"] == "WS-EOF"
        assert result["until_condition"]["right_operand"] == "'Y'"

    def test_perform_statement_to_dict_varying(self):
        """Test PerformStatement to_dict for VARYING variant."""
        location = SourceLocation(1, 1)
        perform_stmt = PerformStatement(location)

        # Create condition
        condition = ConditionalExpression(">", SourceLocation(1, 40))
        condition.set_left_operand("IDX")
        condition.set_right_operand("MAX-ITEMS")

        perform_stmt.set_target_paragraph("PROCESS-ARRAY")
        perform_stmt.set_varying_clause("IDX", "1", "1", condition)

        result = perform_stmt.to_dict()

        assert result["perform_type"] == "VARYING"
        assert result["varying_clause"]["variable"] == "IDX"
        assert result["varying_clause"]["from_value"] == "1"
        assert result["varying_clause"]["by_value"] == "1"
        assert result["until_condition"] is not None

    # ============================================================================
    # Phase 3.1: NEW TESTS - Model Extensions for test_timing and variable TIMES
    # ============================================================================

    def test_perform_statement_test_timing_default(self):
        """Test that test_timing defaults to 'BEFORE'."""
        location = SourceLocation(1, 1)
        perform_stmt = PerformStatement(location)

        # Default should be BEFORE
        assert perform_stmt.test_timing == "BEFORE"

    def test_perform_statement_test_timing_after(self):
        """Test setting test_timing to AFTER."""
        location = SourceLocation(1, 1)
        perform_stmt = PerformStatement(location)

        perform_stmt.set_test_timing("AFTER")

        assert perform_stmt.test_timing == "AFTER"

    def test_perform_statement_test_timing_before(self):
        """Test explicitly setting test_timing to BEFORE."""
        location = SourceLocation(1, 1)
        perform_stmt = PerformStatement(location)

        # Change from default
        perform_stmt.set_test_timing("AFTER")
        assert perform_stmt.test_timing == "AFTER"

        # Change back
        perform_stmt.set_test_timing("BEFORE")
        assert perform_stmt.test_timing == "BEFORE"

    def test_perform_statement_test_timing_case_insensitive(self):
        """Test that set_test_timing is case-insensitive."""
        location = SourceLocation(1, 1)
        perform_stmt = PerformStatement(location)

        # Set with lowercase
        perform_stmt.set_test_timing("before")
        assert perform_stmt.test_timing == "BEFORE"

        # Set with mixed case
        perform_stmt.set_test_timing("AfTeR")
        assert perform_stmt.test_timing == "AFTER"

    def test_perform_statement_test_timing_invalid_value(self):
        """Test that invalid test_timing values raise ValueError."""
        location = SourceLocation(1, 1)
        perform_stmt = PerformStatement(location)

        with pytest.raises(ValueError, match="Invalid test timing"):
            perform_stmt.set_test_timing("INVALID")

        with pytest.raises(ValueError, match="Invalid test timing"):
            perform_stmt.set_test_timing("MIDDLE")

    def test_perform_statement_test_timing_chaining(self):
        """Test that set_test_timing returns self for method chaining."""
        location = SourceLocation(1, 1)
        perform_stmt = PerformStatement(location)

        result = perform_stmt.set_test_timing("AFTER")

        assert result is perform_stmt
        assert perform_stmt.test_timing == "AFTER"

    def test_perform_statement_times_count_numeric(self):
        """Test times_count with numeric literal."""
        location = SourceLocation(1, 1)
        perform_stmt = PerformStatement(location)

        perform_stmt.set_times_clause(10)

        assert perform_stmt.times_count == 10
        assert isinstance(perform_stmt.times_count, int)

    def test_perform_statement_times_count_variable(self):
        """Test times_count with variable name."""
        location = SourceLocation(1, 1)
        perform_stmt = PerformStatement(location)

        perform_stmt.set_times_clause("WS-COUNT")

        assert perform_stmt.times_count == "WS-COUNT"
        assert isinstance(perform_stmt.times_count, str)
        assert perform_stmt.perform_type == "TIMES"

    def test_perform_statement_times_count_zero(self):
        """Test times_count with zero (valid edge case)."""
        location = SourceLocation(1, 1)
        perform_stmt = PerformStatement(location)

        perform_stmt.set_times_clause(0)

        assert perform_stmt.times_count == 0
        assert perform_stmt.perform_type == "TIMES"

    def test_perform_statement_times_count_large_number(self):
        """Test times_count with large number."""
        location = SourceLocation(1, 1)
        perform_stmt = PerformStatement(location)

        perform_stmt.set_times_clause(999999)

        assert perform_stmt.times_count == 999999
        assert perform_stmt.perform_type == "TIMES"

    def test_perform_statement_times_count_variable_names(self):
        """Test times_count with various valid variable names."""
        location = SourceLocation(1, 1)

        variable_names = ["COUNT", "COUNTER", "WS-COUNT", "WS-LOOP-COUNT", "I"]

        for var_name in variable_names:
            perform_stmt = PerformStatement(location)
            perform_stmt.set_times_clause(var_name)
            assert perform_stmt.times_count == var_name

    def test_perform_statement_to_dict_with_test_timing(self):
        """Test to_dict includes test_timing."""
        location = SourceLocation(1, 1)
        perform_stmt = PerformStatement(location)

        perform_stmt.set_test_timing("AFTER")

        result = perform_stmt.to_dict()

        assert "test_timing" in result
        assert result["test_timing"] == "AFTER"

    def test_perform_statement_to_dict_test_timing_default(self):
        """Test to_dict includes default test_timing."""
        location = SourceLocation(1, 1)
        perform_stmt = PerformStatement(location)

        result = perform_stmt.to_dict()

        assert "test_timing" in result
        assert result["test_timing"] == "BEFORE"

    def test_perform_statement_to_dict_times_numeric(self):
        """Test to_dict with numeric times_count."""
        location = SourceLocation(1, 1)
        perform_stmt = PerformStatement(location)

        perform_stmt.set_times_clause(5)

        result = perform_stmt.to_dict()

        assert result["times_count"] == 5
        assert isinstance(result["times_count"], int)

    def test_perform_statement_to_dict_times_variable(self):
        """Test to_dict with variable times_count."""
        location = SourceLocation(1, 1)
        perform_stmt = PerformStatement(location)

        perform_stmt.set_times_clause("WS-COUNT")

        result = perform_stmt.to_dict()

        assert result["times_count"] == "WS-COUNT"
        assert isinstance(result["times_count"], str)

    def test_perform_statement_complex_with_test_timing_and_until(self):
        """Test complex PERFORM with both test_timing and UNTIL."""
        location = SourceLocation(1, 1)
        perform_stmt = PerformStatement(location)

        # Create condition
        condition = ConditionalExpression("=", SourceLocation(1, 20))
        condition.set_left_operand("WS-EOF")
        condition.set_right_operand("'Y'")

        perform_stmt.set_target_paragraph("PROCESS")
        perform_stmt.set_test_timing("AFTER")
        perform_stmt.set_until_clause(condition)

        result = perform_stmt.to_dict()

        assert result["perform_type"] == "UNTIL"
        assert result["test_timing"] == "AFTER"
        assert result["until_condition"] is not None

    def test_perform_statement_complex_with_test_timing_and_times(self):
        """Test complex PERFORM with both test_timing and TIMES."""
        location = SourceLocation(1, 1)
        perform_stmt = PerformStatement(location)

        perform_stmt.set_target_paragraph("PROCESS")
        perform_stmt.set_test_timing("BEFORE")
        perform_stmt.set_times_clause("WS-COUNT")

        result = perform_stmt.to_dict()

        assert result["perform_type"] == "TIMES"
        assert result["test_timing"] == "BEFORE"
        assert result["times_count"] == "WS-COUNT"

    def test_perform_statement_complex_varying_with_test_timing(self):
        """Test complex PERFORM VARYING with test_timing."""
        location = SourceLocation(1, 1)
        perform_stmt = PerformStatement(location)

        condition = ConditionalExpression(">", SourceLocation(1, 40))
        condition.set_left_operand("IDX")
        condition.set_right_operand("100")

        perform_stmt.set_target_paragraph("PROCESS-ARRAY")
        perform_stmt.set_test_timing("AFTER")
        perform_stmt.set_varying_clause("IDX", "1", "1", condition)

        result = perform_stmt.to_dict()

        assert result["perform_type"] == "VARYING"
        assert result["test_timing"] == "AFTER"
        assert result["varying_clause"]["variable"] == "IDX"
