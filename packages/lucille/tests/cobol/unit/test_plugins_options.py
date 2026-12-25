"""
Comprehensive unit tests for lucille.cobol.plugins.options and .errors.
Achieves 100% statement and branch coverage.

This module tests:
- ErrorRecoveryMode and DialectType enums
- MemoryConfiguration and SerializationConfig dataclasses with validation
- ParseError hierarchy (ParseError, LexerError, UnterminatedStringError, MemoryLimitExceededError)
- ParseStatistics class with timing functionality
"""

from unittest.mock import patch

import pytest

from lucille.cobol.plugins.errors import (
    LexerError,
    MemoryLimitExceededError,
    ParseError,
    UnterminatedStringError,
)
from lucille.cobol.plugins.options import (
    DialectType,
    ErrorRecoveryMode,
    MemoryConfiguration,
    ParseStatistics,
    SerializationConfig,
)


class TestErrorRecoveryMode:
    """Test ErrorRecoveryMode enum values and properties."""

    def test_error_recovery_mode_values(self):
        """Test enum has correct values."""
        assert ErrorRecoveryMode.FAIL_FAST.value == "fail_fast"
        assert ErrorRecoveryMode.COLLECT_ALL.value == "collect_all"

    def test_error_recovery_mode_iteration(self):
        """Test enum iteration."""
        modes = list(ErrorRecoveryMode)
        assert len(modes) == 2
        assert ErrorRecoveryMode.FAIL_FAST in modes
        assert ErrorRecoveryMode.COLLECT_ALL in modes


class TestDialectType:
    """Test DialectType enum values and properties."""

    def test_dialect_type_values(self):
        """Test enum has correct values."""
        assert DialectType.ANSI_COBOL.value == "ansi_cobol"
        assert DialectType.IBM_ENTERPRISE.value == "ibm_enterprise"
        assert DialectType.MICRO_FOCUS.value == "micro_focus"
        assert DialectType.GNU_COBOL.value == "gnu_cobol"

    def test_dialect_type_iteration(self):
        """Test enum iteration."""
        dialects = list(DialectType)
        assert len(dialects) == 4
        assert DialectType.ANSI_COBOL in dialects
        assert DialectType.IBM_ENTERPRISE in dialects
        assert DialectType.MICRO_FOCUS in dialects
        assert DialectType.GNU_COBOL in dialects


class TestMemoryConfiguration:
    """Test MemoryConfiguration dataclass with validation."""

    def test_memory_configuration_creation_defaults(self):
        config = MemoryConfiguration()
        assert config.max_error_count == 1000

    def test_memory_configuration_creation_custom_values(self):
        assert MemoryConfiguration(max_error_count=5).max_error_count == 5

    @pytest.mark.parametrize("value", [0, -1])
    def test_a_non_positive_error_cap_is_refused(self, value):
        with pytest.raises(ValueError, match="max_error_count must be positive"):
            MemoryConfiguration(max_error_count=value)

    @pytest.mark.parametrize(
        "field", ["max_memory_mb", "enable_streaming", "chunk_size_kb"]
    )
    def test_the_unenforced_memory_fields_are_gone(self, field):
        with pytest.raises(TypeError, match=field):
            MemoryConfiguration(**{field: 1})

    def test_memory_configuration_mutable_dataclass(self):
        """Test that dataclass is mutable (not frozen)."""
        config = MemoryConfiguration()
        config.max_error_count = 7
        assert config.max_error_count == 7

    def test_memory_configuration_repr(self):
        repr_str = repr(MemoryConfiguration(max_error_count=12))
        assert "MemoryConfiguration" in repr_str
        assert "max_error_count=12" in repr_str

    def test_memory_configuration_equality(self):
        assert MemoryConfiguration(max_error_count=5) == MemoryConfiguration(
            max_error_count=5
        )
        assert MemoryConfiguration(max_error_count=5) != MemoryConfiguration()


class TestSerializationConfig:
    """Test SerializationConfig dataclass."""

    def test_serialization_config_creation_defaults(self):
        """Test creation with default values."""
        config = SerializationConfig()
        assert config.include_metadata
        assert config.include_source_locations
        assert not config.compact_format

    def test_serialization_config_creation_custom_values(self):
        """Test creation with custom values."""
        config = SerializationConfig(
            include_metadata=False, include_source_locations=False, compact_format=True
        )
        assert not config.include_metadata
        assert not config.include_source_locations
        assert config.compact_format

    def test_serialization_config_mutable_dataclass(self):
        """Test that dataclass is mutable (not frozen)."""
        config = SerializationConfig()
        config.include_metadata = False
        assert not config.include_metadata

    def test_serialization_config_repr(self):
        """Test string representation."""
        config = SerializationConfig(compact_format=True)
        repr_str = repr(config)
        assert "SerializationConfig" in repr_str
        assert "compact_format=True" in repr_str

    def test_serialization_config_equality(self):
        """Test equality comparison."""
        config1 = SerializationConfig(compact_format=True)
        config2 = SerializationConfig(compact_format=True)
        config3 = SerializationConfig(compact_format=False)

        assert config1 == config2
        assert config1 != config3

    def test_serialization_config_all_combinations(self):
        """Test various boolean combinations."""
        configs = [
            SerializationConfig(
                include_metadata=True,
                include_source_locations=True,
                compact_format=True,
            ),
            SerializationConfig(
                include_metadata=True,
                include_source_locations=False,
                compact_format=False,
            ),
            SerializationConfig(
                include_metadata=False,
                include_source_locations=True,
                compact_format=False,
            ),
            SerializationConfig(
                include_metadata=False,
                include_source_locations=False,
                compact_format=True,
            ),
        ]

        assert len(configs) == 4
        # Verify all are different
        for i, config1 in enumerate(configs):
            for j, config2 in enumerate(configs):
                if i != j:
                    assert config1 != config2


class TestParseError:
    """Test base ParseError exception class."""

    def test_parse_error_creation_message_only(self):
        """Test creation with message only."""
        error = ParseError("Test error message")
        assert str(error) == "Parse error: Test error message"
        assert error.message == "Test error message"
        assert error.line_number is None
        assert error.column is None

    def test_parse_error_creation_with_line_column(self):
        """Test creation with line and column."""
        error = ParseError("Test error", line_number=10, column=5)
        assert error.message == "Test error"
        assert error.line_number == 10
        assert error.column == 5

    def test_parse_error_str_with_line_column(self):
        """Test string representation with line and column info."""
        error = ParseError("Syntax error", line_number=15, column=8)
        expected = "line 15, column 8: Syntax error"
        assert str(error) == expected

    def test_parse_error_str_with_line_only(self):
        """Test string representation with line only (column 0 omitted)."""
        error = ParseError("Missing token", line_number=20, column=0)
        expected = "line 20: Missing token"
        assert str(error) == expected

    def test_parse_error_str_with_zero_line(self):
        """Test string representation with line 0."""
        error = ParseError("Unexpected character", line_number=0)
        expected = "Parse error: Unexpected character"  # Line 0 means no line info
        assert str(error) == expected

    def test_parse_error_inheritance(self):
        """Test that ParseError is a proper Exception."""
        error = ParseError("Test")
        assert isinstance(error, Exception)
        assert isinstance(error, ParseError)

    def test_parse_error_zero_line_column(self):
        """Test edge case with zero line and column."""
        error = ParseError("Error at start", line_number=0, column=0)
        expected = "Parse error: Error at start"  # Line 0 means no line info
        assert str(error) == expected

    def test_parse_error_negative_line_column(self):
        """Test edge case with negative values."""
        error = ParseError("Negative position", line_number=-1, column=-5)
        expected = "Parse error: Negative position"  # Negative line shows no position
        assert str(error) == expected

    def test_parse_error_invalid_line_handling(self):
        """Test __str__ with None line_number."""
        error = ParseError("Test message")
        error.line_number = None
        result = str(error)
        assert result == "Parse error: Test message"  # Falls back to no-location format


class TestLexerError:
    """Test LexerError exception class."""

    def test_lexer_error_creation(self):
        """Test LexerError creation."""
        error = LexerError("Invalid token", line_number=5, column=10)
        assert error.message == "Invalid token"
        assert error.line_number == 5
        assert error.column == 10
        assert str(error) == "line 5, column 10: Invalid token"

    def test_lexer_error_inheritance(self):
        """Test LexerError inheritance."""
        error = LexerError("Test error")
        assert isinstance(error, ParseError)
        assert isinstance(error, LexerError)
        assert isinstance(error, Exception)

    def test_lexer_error_without_position(self):
        """Test LexerError without line/column info."""
        error = LexerError("General lexer error")
        assert str(error) == "Parse error: General lexer error"
        assert error.line_number is None
        assert error.column is None


class TestUnterminatedStringError:
    """Test UnterminatedStringError exception class."""

    def test_unterminated_string_error_creation(self):
        """Test UnterminatedStringError creation."""
        error = UnterminatedStringError("String not closed", line_number=3, column=25)
        assert error.message == "String not closed"
        assert error.line_number == 3
        assert error.column == 25
        assert str(error) == "line 3, column 25: String not closed"

    def test_unterminated_string_error_inheritance(self):
        """Test UnterminatedStringError inheritance."""
        error = UnterminatedStringError("Test error")
        assert isinstance(error, LexerError)
        assert isinstance(error, ParseError)
        assert isinstance(error, UnterminatedStringError)
        assert isinstance(error, Exception)

    def test_unterminated_string_error_without_position(self):
        """Test UnterminatedStringError without line/column info."""
        error = UnterminatedStringError("Unterminated string literal")
        assert str(error) == "Parse error: Unterminated string literal"
        assert error.line_number is None
        assert error.column is None


class TestMemoryLimitExceededError:
    """Test MemoryLimitExceededError exception class."""

    def test_memory_limit_exceeded_error_creation(self):
        """Test MemoryLimitExceededError creation."""
        error = MemoryLimitExceededError(current_mb=100.5, limit_mb=64)
        expected_message = "Memory usage 100.5MB exceeds limit of 64MB"
        assert error.message == expected_message
        assert error.current_mb == 100.5
        assert error.limit_mb == 64

    def test_memory_limit_exceeded_error_inheritance(self):
        """Test MemoryLimitExceededError inheritance."""
        error = MemoryLimitExceededError(current_mb=50.0, limit_mb=32)
        assert isinstance(error, ParseError)
        assert isinstance(error, MemoryLimitExceededError)
        assert isinstance(error, Exception)

    def test_memory_limit_exceeded_error_formatting(self):
        """Test message formatting for different values."""
        error1 = MemoryLimitExceededError(current_mb=128.7, limit_mb=128)
        assert "128.7MB" in str(error1)
        assert "128MB" in str(error1)

        error2 = MemoryLimitExceededError(current_mb=1024.0, limit_mb=512)
        assert "1024.0MB" in str(error2)
        assert "512MB" in str(error2)


class TestParseStatistics:
    """Test ParseStatistics class with comprehensive timing functionality."""

    def test_parse_statistics_creation(self):
        """Test ParseStatistics creation with defaults."""
        stats = ParseStatistics()
        assert stats.tokens_processed == 0
        assert stats.lines_processed == 0
        assert stats.lines_parsed == 0
        assert stats.error_count == 0
        assert stats.warning_count == 0
        assert stats.memory_peak_mb == 0.0
        assert stats.parse_time_seconds == 0.0
        assert stats.total_time_ms == 0.0
        assert stats._start_time is None

    def test_parse_statistics_start_timing(self):
        """Test start_timing method."""
        stats = ParseStatistics()
        with patch("time.perf_counter", return_value=1000.0):
            stats.start_timing()

        assert stats._start_time == 1000.0

    def test_parse_statistics_end_timing(self):
        """Test end_timing method."""
        stats = ParseStatistics()
        with patch("time.perf_counter", side_effect=[1000.0, 1005.0]):
            stats.start_timing()
            stats.end_timing()

        assert stats._start_time == 1000.0
        assert stats.parse_time_seconds == 5.0
        assert stats.total_time_ms == 5000.0

    def test_parse_statistics_end_timing_no_start(self):
        """Test end_timing when start_timing was not called."""
        stats = ParseStatistics()
        with patch("time.perf_counter", return_value=1005.0):
            stats.end_timing()  # Should not crash

        # Should remain 0 since no start time was set
        assert stats.parse_time_seconds == 0.0
        assert stats.total_time_ms == 0.0

    def test_parse_statistics_timing_precision(self):
        """Test timing precision and calculation."""
        stats = ParseStatistics()
        with patch("time.perf_counter", side_effect=[1000.123, 1000.456]):
            stats.start_timing()
            stats.end_timing()

        assert abs(stats.parse_time_seconds - 0.333) < 0.001
        assert abs(stats.total_time_ms - 333.0) < 1.0

    def test_parse_statistics_increment_counters(self):
        """Test setting various counters."""
        stats = ParseStatistics()

        # Test setting counter values
        stats.tokens_processed = 100
        stats.lines_processed = 50
        stats.lines_parsed = 45
        stats.error_count = 3
        stats.warning_count = 7
        stats.memory_peak_mb = 128.5

        assert stats.tokens_processed == 100
        assert stats.lines_processed == 50
        assert stats.lines_parsed == 45
        assert stats.error_count == 3
        assert stats.warning_count == 7
        assert stats.memory_peak_mb == 128.5

    def test_parse_statistics_reset(self):
        """Test reset method."""
        stats = ParseStatistics()

        # Set some values
        stats.tokens_processed = 100
        stats.lines_processed = 50
        stats.lines_parsed = 45
        stats.error_count = 3
        stats.warning_count = 7
        stats.memory_peak_mb = 128.5
        stats.parse_time_seconds = 5.0
        stats._start_time = 1000.0

        # Reset
        stats.reset()

        # Verify all values are reset
        assert stats.tokens_processed == 0
        assert stats.lines_processed == 0
        assert stats.lines_parsed == 0
        assert stats.error_count == 0
        assert stats.warning_count == 0
        assert stats.memory_peak_mb == 0.0
        assert stats.parse_time_seconds == 0.0
        assert stats.total_time_ms == 0.0
        assert stats._start_time is None

    def test_parse_statistics_complete_workflow(self):
        """Test complete timing workflow."""
        stats = ParseStatistics()

        with patch("time.perf_counter", side_effect=[1000.0, 1003.0]):
            # Start timing
            stats.start_timing()
            assert stats._start_time == 1000.0

            # Process some data
            stats.tokens_processed = 1500
            stats.lines_processed = 75
            stats.error_count = 2

            # End timing
            stats.end_timing()

            # Check timing results
            assert stats.parse_time_seconds == 3.0
            assert stats.total_time_ms == 3000.0

    def test_parse_statistics_multiple_start_timing(self):
        """Test multiple calls to start_timing."""
        stats = ParseStatistics()

        with patch("time.perf_counter", side_effect=[1000.0, 1002.0]):
            stats.start_timing()
            first_start = stats._start_time

            stats.start_timing()  # Should update start time
            second_start = stats._start_time

            assert first_start == 1000.0
            assert second_start == 1002.0

    def test_parse_statistics_to_dict(self):
        """Test conversion to dictionary."""
        stats = ParseStatistics()
        stats.tokens_processed = 100
        stats.lines_processed = 50
        stats.lines_parsed = 45
        stats.error_count = 3
        stats.warning_count = 7
        stats.memory_peak_mb = 128.5
        stats.parse_time_seconds = 2.5
        stats.total_time_ms = 2500.0

        result = stats.to_dict()
        expected = {
            "lines_processed": 50,
            "lines_parsed": 45,
            "tokens_processed": 100,
            "memory_peak_mb": 128.5,
            "parse_time_seconds": 2.5,
            "total_time_ms": 2500.0,
            "error_count": 3,
            "warning_count": 7,
        }

        assert result == expected

    def test_parse_statistics_edge_case_zero_timing(self):
        """Test edge case where timing is zero."""
        stats = ParseStatistics()
        with patch("time.perf_counter", side_effect=[1000.0, 1000.0]):
            stats.start_timing()
            stats.end_timing()

        assert stats.parse_time_seconds == 0.0
        assert stats.total_time_ms == 0.0


class TestModuleIntegration:
    """Test integration between different components of the module."""

    def test_error_hierarchy_complete(self):
        """Test complete error hierarchy."""
        # Create errors with different inheritance levels
        base_error = ParseError("Base error")
        lexer_error = LexerError("Lexer error")
        string_error = UnterminatedStringError("String error")
        memory_error = MemoryLimitExceededError(current_mb=100.0, limit_mb=64)

        # Test inheritance relationships
        assert isinstance(lexer_error, ParseError)
        assert isinstance(string_error, LexerError)
        assert isinstance(string_error, ParseError)
        assert isinstance(memory_error, ParseError)

        # Test that all are exceptions
        for error in [base_error, lexer_error, string_error, memory_error]:
            assert isinstance(error, Exception)

    def test_configuration_with_statistics(self):
        """Test using configurations with statistics."""
        memory_config = MemoryConfiguration(max_error_count=512)
        serialization_config = SerializationConfig(compact_format=True)
        statistics = ParseStatistics()

        # Simulate using them together
        statistics.start_timing()
        statistics.tokens_processed = 10000
        statistics.end_timing()

        assert statistics.tokens_processed > 0
        assert memory_config.max_error_count == 512
        assert serialization_config.compact_format

    def test_enum_values_in_configurations(self):
        """Test that enum values can be used with other components."""
        # Create instances of enums
        recovery_mode = ErrorRecoveryMode.COLLECT_ALL
        dialect_type = DialectType.IBM_ENTERPRISE

        # These would typically be used in parser configuration
        assert recovery_mode.value == "collect_all"
        assert dialect_type.value == "ibm_enterprise"

        # Verify they can be compared and used in conditionals
        if recovery_mode == ErrorRecoveryMode.COLLECT_ALL:
            config = MemoryConfiguration(max_error_count=1024)
        else:
            config = MemoryConfiguration(max_error_count=1)

        assert config.max_error_count == 1024


# Additional edge case tests to ensure 100% coverage
class TestEdgeCases:
    """Test edge cases and boundary conditions."""

    def test_parse_error_all_string_format_combinations(self):
        """Test all string format combinations for ParseError."""
        # No line, no column — falls back to "Parse error: message"
        error1 = ParseError("message")
        assert str(error1) == "Parse error: message"

        # Line > 0, column 0 — column omitted (falsy)
        error2 = ParseError("message", line_number=5, column=0)
        assert str(error2) == "line 5: message"

        # Both line and column > 0
        error3 = ParseError("message", line_number=5, column=10)
        assert str(error3) == "line 5, column 10: message"

    def test_statistics_timing_workflow_coverage(self):
        """Test timing workflow to ensure all code paths are covered."""
        stats = ParseStatistics()

        # Test start timing
        with patch("time.perf_counter", return_value=1000.0):
            stats.start_timing()
        assert stats._start_time == 1000.0

        # Test end timing with start time set
        with patch("time.perf_counter", return_value=1005.0):
            stats.end_timing()
        assert stats.parse_time_seconds == 5.0
        assert stats.total_time_ms == 5000.0

        # Test reset functionality
        stats.reset()
        assert stats._start_time is None
        assert stats.parse_time_seconds == 0.0


if __name__ == "__main__":
    # Run the tests
    pytest.main([__file__, "-v", "--tb=short"])
