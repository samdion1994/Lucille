"""
Regression tests for public API stability.

These tests verify that all exports in lucille.cobol.__all__ remain importable
and that core parse functions return objects with the expected shape.
Any accidental removal of a public symbol will be caught here.
"""

import pytest

import lucille.cobol

# ── Importability ──────────────────────────────────────────────────────────────


class TestAllExportsImportable:
    """Every name in __all__ must be importable from lucille.cobol."""

    @pytest.mark.parametrize("name", lucille.cobol.__all__)
    def test_symbol_is_accessible(self, name):
        assert hasattr(lucille.cobol, name), (
            f"lucille.cobol.{name} is in __all__ but cannot be accessed"
        )

    def test_star_import_matches_all(self):
        """Importing * from lucille.cobol should expose every __all__ name."""
        ns = {}
        exec("from lucille.cobol import *", ns)
        for name in lucille.cobol.__all__:
            assert name in ns, f"{name!r} missing from 'from lucille.cobol import *'"


# ── ParseResult contract ───────────────────────────────────────────────────────

MINIMAL_COBOL = """\
IDENTIFICATION DIVISION.
PROGRAM-ID. REGTEST.
PROCEDURE DIVISION.
    STOP RUN.
"""


class TestParseResultContract:
    """parse_cobol() must return a ParseResult with stable fields."""

    def test_parse_result_has_ast(self):
        result = lucille.cobol.parse_cobol(MINIMAL_COBOL)
        assert result is not None
        assert result.ast is not None

    def test_parse_result_ast_is_cobol_program(self):
        result = lucille.cobol.parse_cobol(MINIMAL_COBOL)
        assert isinstance(result.ast, lucille.cobol.CobolProgram)

    def test_parse_result_errors_is_list(self):
        result = lucille.cobol.parse_cobol(MINIMAL_COBOL)
        assert isinstance(result.errors, list)

    def test_parse_result_warnings_is_list(self):
        result = lucille.cobol.parse_cobol(MINIMAL_COBOL)
        assert isinstance(result.warnings, list)

    def test_parse_result_statistics_present(self):
        result = lucille.cobol.parse_cobol(MINIMAL_COBOL)
        assert result.statistics is not None

    def test_cobol_parser_class_instantiates(self):
        parser = lucille.cobol.CobolParser()
        assert parser is not None

    def test_cobol_parser_with_error_recovery(self):
        parser = lucille.cobol.CobolParser(
            error_recovery=lucille.cobol.ErrorRecoveryMode.COLLECT_ALL
        )
        result = parser.parse(MINIMAL_COBOL)
        assert result is not None

    def test_program_name_populated(self):
        result = lucille.cobol.parse_cobol(MINIMAL_COBOL)
        assert result.ast.program_name == "REGTEST"

    def test_ast_to_json_returns_string(self):
        result = lucille.cobol.parse_cobol(MINIMAL_COBOL)
        json_str = result.ast.to_json()
        assert isinstance(json_str, str)
        assert len(json_str) > 0

    def test_ast_to_dict_returns_dict(self):
        result = lucille.cobol.parse_cobol(MINIMAL_COBOL)
        d = result.ast.to_dict()
        assert isinstance(d, dict)
        assert "program_name" in d


# ── Exception hierarchy ────────────────────────────────────────────────────────


class TestExceptionHierarchy:
    """Public exceptions must be catchable as their documented base types."""

    def test_preprocessing_error_is_exception(self):
        assert issubclass(lucille.cobol.PreprocessingError, Exception)

    def test_circular_reference_error_is_preprocessing_error(self):
        assert issubclass(
            lucille.cobol.CircularReferenceError, lucille.cobol.PreprocessingError
        )

    def test_copybook_not_found_is_preprocessing_error(self):
        assert issubclass(
            lucille.cobol.CopybookNotFoundError, lucille.cobol.PreprocessingError
        )

    def test_path_traversal_error_is_preprocessing_error(self):
        assert issubclass(
            lucille.cobol.PathTraversalError, lucille.cobol.PreprocessingError
        )

    def test_encoding_error_is_preprocessing_error(self):
        assert issubclass(lucille.cobol.EncodingError, lucille.cobol.PreprocessingError)

    def test_nesting_depth_error_is_preprocessing_error(self):
        assert issubclass(
            lucille.cobol.NestingDepthError, lucille.cobol.PreprocessingError
        )

    def test_parse_error_is_exception(self):
        assert issubclass(lucille.cobol.ParseError, Exception)
