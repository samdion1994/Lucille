"""Contract tests — API stability, ParseResult shape, version."""

import zlens.asm
from zlens.asm import parse_hlasm
from zlens.asm.plugins.options import ParseStatistics
from zlens.asm.plugins.result import ParseResult


class TestVersionContract:
    def test_version_exists(self):
        assert hasattr(zlens.asm, "__version__")
        assert isinstance(zlens.asm.__version__, str)

    def test_version_format(self):
        parts = zlens.asm.__version__.split(".")
        assert len(parts) == 3


class TestParseResultContract:
    def _parse(self) -> ParseResult:
        return parse_hlasm("MYRTN    CSECT\n         END")

    def test_result_has_success(self):
        result = self._parse()
        assert hasattr(result, "success")
        assert isinstance(result.success, bool)

    def test_result_has_ast(self):
        result = self._parse()
        assert hasattr(result, "ast")

    def test_result_has_errors(self):
        result = self._parse()
        assert hasattr(result, "errors")
        assert isinstance(result.errors, list)

    def test_result_has_statistics(self):
        result = self._parse()
        assert hasattr(result, "statistics")
        assert isinstance(result.statistics, ParseStatistics)

    def test_result_to_dict(self):
        result = self._parse()
        d = result.to_dict()
        assert "success" in d
        assert "errors" in d
        assert "statistics" in d


class TestPublicApiContract:
    def test_parse_hlasm_callable(self):
        assert callable(parse_hlasm)

    def test_hlasm_parser_importable(self):
        from zlens.asm import HlasmParser

        assert HlasmParser is not None

    def test_hlasm_lexer_importable(self):
        from zlens.asm import HlasmLexer

        assert HlasmLexer is not None

    def test_error_recovery_mode_importable(self):
        from zlens.asm import ErrorRecoveryMode

        assert ErrorRecoveryMode.FAIL_FAST is not None
        assert ErrorRecoveryMode.COLLECT_ALL is not None
