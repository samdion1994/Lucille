"""R17: the deprecated module aliases are gone in 2.0.0.

Importing an old path raises ImportError; the new homes still import.
"""

from __future__ import annotations

import importlib

import pytest

pytestmark = pytest.mark.unit

REMOVED_MODULES = {
    "lucille.cobol.definitions": "lucille.defs.api",
    "lucille.cobol.definitions.bms": "lucille.defs.api",
    "lucille.cobol.definitions.csd": "lucille.defs.api",
    "lucille.cobol.definitions.ddl": "lucille.defs.api",
    "lucille.cobol.definitions.ims": "lucille.defs.api",
    "lucille.mock.cli.ai_mode": "lucille.mock.project.ai_mode",
    "lucille.mock.cli.config": "lucille.mock.project.config",
    "lucille.mock.cli.copybook_aliases": "lucille.mock.project.copybook_aliases",
    "lucille.mock.cli.discovery": "lucille.mock.project.discovery",
    "lucille.mock.cli.checks": "lucille.mock.engine.checks",
    "lucille.mock.cli.mainframe_export": "lucille.mock.engine.mainframe_export",
}


@pytest.mark.parametrize("old,new", sorted(REMOVED_MODULES.items()))
def test_removed_module_raises_import_error(old: str, new: str) -> None:
    with pytest.raises(ImportError):
        importlib.import_module(old)
    importlib.import_module(new)
