"""lucille.asm uses the lucille.core symbols, and keeps its old import paths."""

from lucille.asm import ErrorRecoveryMode, parse_hlasm
from lucille.asm.lexer import split_source_lines
from lucille.asm.models.ast_base import SourceLocation
from lucille.asm.plugins.options import ErrorRecoveryMode as PluginsErrorRecoveryMode
from lucille.core.lines import split_source_lines as core_split_source_lines
from lucille.core.location import SourceLocation as CoreSourceLocation
from lucille.core.recovery import ErrorRecoveryMode as CoreErrorRecoveryMode


class TestReExports:
    def test_split_source_lines_is_the_core_function(self):
        assert split_source_lines is core_split_source_lines

    def test_source_location_is_the_core_class(self):
        assert SourceLocation is CoreSourceLocation

    def test_error_recovery_mode_is_the_core_enum(self):
        assert ErrorRecoveryMode is CoreErrorRecoveryMode
        assert PluginsErrorRecoveryMode is CoreErrorRecoveryMode


class TestSplitSourceLines:
    def test_record_breaks_only(self):
        assert split_source_lines("A\r\nB\rC\nD\n") == ["A", "B", "C", "D"]

    def test_nel_and_form_feed_stay_in_the_record(self):
        assert split_source_lines("A\x85B\x0cC\nD") == ["A\x85B\x0cC", "D"]

    def test_empty(self):
        assert split_source_lines("") == []


class TestParserUsesCore:
    SOURCE = "PROG     CSECT\n         CALL  SUBA\n         END\n"

    def test_statement_location_is_a_core_location(self):
        result = parse_hlasm(self.SOURCE)
        assert result.ast is not None
        dep = result.ast.dependencies[0]
        assert isinstance(dep.location, CoreSourceLocation)
        assert str(dep.location) == "Line 2, Column 1"

    def test_lines_processed_ignores_nel(self):
        result = parse_hlasm("PROG     CSECT\x85X\n         END\n")
        assert result.statistics.lines_processed == 2

    def test_core_recovery_mode_accepted(self):
        result = parse_hlasm(
            self.SOURCE, recovery_mode=CoreErrorRecoveryMode.COLLECT_ALL
        )
        assert result.ast is not None
