"""Tests for ErrorRecoveryMode, ParseError, ParseStatistics, configs."""

import pytest

from lucille.asm.plugins.errors import ParseError
from lucille.asm.plugins.options import (
    ErrorRecoveryMode,
    MemoryConfiguration,
    ParseStatistics,
    SerializationConfig,
)


class TestErrorRecoveryMode:
    def test_fail_fast_value(self):
        assert ErrorRecoveryMode.FAIL_FAST.value == "fail_fast"

    def test_collect_all_value(self):
        assert ErrorRecoveryMode.COLLECT_ALL.value == "collect_all"


class TestParseError:
    def test_basic_creation(self):
        err = ParseError("syntax error", line=5, column=10)
        assert err.line == 5
        assert err.column == 10
        assert "syntax error" in str(err)

    def test_string_representation_with_line(self):
        err = ParseError("bad token", line=3, column=1)
        s = str(err)
        assert "3" in s

    def test_zero_line_omits_location(self):
        err = ParseError("generic error")
        assert str(err) == "generic error"

    def test_from_source_location(self):
        from lucille.asm.models.ast_base import SourceLocation

        err = ParseError("oops", location=SourceLocation(line=7, column=4))
        assert err.line == 7
        assert err.column == 4
        assert "Line 7, Column 4" in str(err)

    def test_non_numeric_line_column_default_to_zero(self):
        err = ParseError("bad", line="notanumber", column="nope")
        assert err.line == 0
        assert err.column == 0

    def test_string_numeric_line_column_parsed(self):
        err = ParseError("bad", line="12", column="3")
        assert err.line == 12
        assert err.column == 3


class TestParseStatistics:
    def test_default_values(self):
        stats = ParseStatistics()
        assert stats.lines_processed == 0
        assert stats.error_count == 0

    def test_to_dict(self):
        stats = ParseStatistics(lines_processed=100, error_count=2)
        d = stats.to_dict()
        assert d["lines_processed"] == 100
        assert d["error_count"] == 2


class TestMemoryConfiguration:
    def test_default_values(self):
        cfg = MemoryConfiguration()
        assert cfg.max_error_count == 1000

    def test_invalid_error_cap_raises(self):
        with pytest.raises(ValueError):
            MemoryConfiguration(max_error_count=0)


class TestSerializationConfig:
    def test_default_values(self):
        cfg = SerializationConfig()
        assert cfg.include_metadata is True
        assert cfg.compact_format is False
