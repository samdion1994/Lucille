"""lucille.defs.api: the surface other packages import the definition parsers from."""

from __future__ import annotations

import lucille.defs
import lucille.defs.api


def test_api_exports_the_package_surface() -> None:
    assert set(lucille.defs.api.__all__) == set(lucille.defs.__all__)
    for name in lucille.defs.api.__all__:
        assert getattr(lucille.defs.api, name) is getattr(lucille.defs, name)


def test_api_parses_a_member() -> None:
    report = lucille.defs.api.parse_definitions(
        "CREATE TABLE ACCT (ID INTEGER NOT NULL);\n"
    )
    assert isinstance(report, lucille.defs.api.DdlDefinitions)
    assert [table.name for table in report.tables] == ["ACCT"]
