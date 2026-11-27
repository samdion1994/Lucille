"""zlens.defs.api: the surface other packages import the definition parsers from."""

from __future__ import annotations

import zlens.defs
import zlens.defs.api


def test_api_exports_the_package_surface() -> None:
    assert set(zlens.defs.api.__all__) == set(zlens.defs.__all__)
    for name in zlens.defs.api.__all__:
        assert getattr(zlens.defs.api, name) is getattr(zlens.defs, name)


def test_api_parses_a_member() -> None:
    report = zlens.defs.api.parse_definitions(
        "CREATE TABLE ACCT (ID INTEGER NOT NULL);\n"
    )
    assert isinstance(report, zlens.defs.api.DdlDefinitions)
    assert [table.name for table in report.tables] == ["ACCT"]
