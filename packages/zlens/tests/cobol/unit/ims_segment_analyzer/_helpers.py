"""Helpers shared by the IMS segment analyzer tests."""

from tests.cobol._builders import FAIL_FAST, parse
from zlens.cobol.models.ast_base import SourceLocation
from zlens.cobol.models.data_items import CobolDataItem

# ── Helpers ───────────────────────────────────────────────────────────────────


def _make_loc(line: int = 1, col: int = 1) -> SourceLocation:
    return SourceLocation(line, col)


def _make_data_item(
    name: str, level: int = 5, value: str | None = None
) -> CobolDataItem:
    item = CobolDataItem(name, level, _make_loc())
    if value is not None:
        item.set_value_clause(value)
    return item


def _parse(source: str):
    """Parse a fixed-format COBOL source string and assert success."""
    result = parse(source, recovery=FAIL_FAST)
    assert result.ast is not None, f"Parse failed: {result.errors}"
    return result.ast
