"""ORACLE-C3 (parser-harness compiler oracle): usages outside IBM Enterprise
COBOL written without the USAGE keyword (``PIC 9(4) COMP-X``, ``BINARY-C-LONG``,
``FLOAT-DECIMAL-16``, ``PROGRAM-POINTER``) were dropped as unparsed tokens, so
the item was sized as DISPLAY or as 0 bytes and every length read as exact.
Now they are read as the usage: reported as unsupported, with the item's
length, the lengths of the groups holding it and every later offset flagged.
"""

from __future__ import annotations

from typing import Any

import pytest

from lucille.cobol.layout.offsets import compute_program_data_items
from tests.cobol._builders import parse


def _layout(entries: str) -> tuple[Any, dict[str, Any]]:
    source = (
        "       IDENTIFICATION DIVISION.\n"
        "       PROGRAM-ID. T.\n"
        "       DATA DIVISION.\n"
        "       WORKING-STORAGE SECTION.\n"
        "       01 R.\n"
        f"{entries}"
        "          05 L PIC X(3).\n"
        "       PROCEDURE DIVISION.\n"
        "           GOBACK.\n"
    )
    result = parse(source)
    assert result.errors == []
    return result, compute_program_data_items(result.ast)


@pytest.mark.parametrize(
    "entry, usage",
    [
        ("05 X PIC 9(4) COMP-X.", "COMP-X"),
        ("05 X PIC 9(4) COMP-6.", "COMP-6"),
        ("05 X BINARY-C-LONG.", "BINARY-C-LONG"),
        ("05 X FLOAT-DECIMAL-16.", "FLOAT-DECIMAL-16"),
        ("05 X PROGRAM-POINTER.", "PROGRAM-POINTER"),
    ],
)
def test_bare_vendor_usage_is_flagged_not_guessed(entry: str, usage: str) -> None:
    result, layout = _layout(f"          {entry}\n")
    assert [w for w in result.warnings if "Unparsed token" in w] == []
    assert any(f"Unsupported USAGE '{usage}'" in w for w in result.warnings)
    items = {i["qualified_name"]: i for i in layout["items"]}
    assert items["R.X"]["usage"] == usage
    assert items["R.X"].get("length_ambiguous") is True
    assert items["R"].get("length_ambiguous") is True
    assert items["R.L"]["offset_ambiguous"] is True
    assert any(u.startswith(f"R.X: USAGE {usage}") for u in layout["unresolved"])


def test_bare_fixed_size_usage_is_sized_exactly() -> None:
    # COBOL 2002 fixed-size usages are known: exact, no flag, no warning.
    result, layout = _layout(
        "          05 A BINARY-CHAR UNSIGNED.\n          05 B BINARY-LONG.\n"
    )
    assert result.warnings == []
    items = {i["qualified_name"]: i for i in layout["items"]}
    assert (items["R.A"]["byte_length"], items["R.B"]["byte_length"]) == (1, 4)
    assert items["R.L"]["byte_offset"] == 5
    assert "length_ambiguous" not in items["R"]


def test_explicit_usage_is_not_overridden() -> None:
    # A usage-shaped word after an explicit USAGE stays a dropped token.
    result, layout = _layout("          05 X PIC 9(4) USAGE COMP COMP-X.\n")
    items = {i["qualified_name"]: i for i in layout["items"]}
    assert items["R.X"]["usage"] == "COMP"
    assert any("Unparsed token 'COMP-X'" in w for w in result.warnings)
