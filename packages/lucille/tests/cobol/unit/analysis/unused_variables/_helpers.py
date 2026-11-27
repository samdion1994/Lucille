"""Helpers shared by the unused variable tests."""

from lucille.cobol.analysis.unused_variables import (
    UnusedVariableAnalyzer,
    UnusedVariableReport,
)
from tests.cobol._builders import FAIL_FAST, parse


def _analyze(src: str, **kwargs) -> UnusedVariableReport:
    result = parse(src, recovery=FAIL_FAST)
    assert result.ast is not None, "\n".join(str(e) for e in result.errors)
    return UnusedVariableAnalyzer().analyze(result.ast, **kwargs)


def _names(report: UnusedVariableReport) -> set[str]:
    return {item.name for item in report.unused_items}
