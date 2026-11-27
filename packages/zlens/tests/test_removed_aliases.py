"""R17: the deprecated module aliases are gone in 2.0.0.

Importing an old path raises ImportError; the new homes still import.
"""

from __future__ import annotations

import importlib

import pytest

pytestmark = pytest.mark.unit

REMOVED_MODULES = {
    "zlens.cobol.definitions": "zlens.defs.api",
    "zlens.cobol.definitions.bms": "zlens.defs.api",
    "zlens.cobol.definitions.csd": "zlens.defs.api",
    "zlens.cobol.definitions.ddl": "zlens.defs.api",
    "zlens.cobol.definitions.ims": "zlens.defs.api",
    "zlens.mock.cli.ai_mode": "zlens.mock.project.ai_mode",
    "zlens.mock.cli.config": "zlens.mock.project.config",
    "zlens.mock.cli.copybook_aliases": "zlens.mock.project.copybook_aliases",
    "zlens.mock.cli.discovery": "zlens.mock.project.discovery",
    "zlens.mock.cli.checks": "zlens.mock.engine.checks",
    "zlens.mock.cli.mainframe_export": "zlens.mock.engine.mainframe_export",
}


@pytest.mark.parametrize("old,new", sorted(REMOVED_MODULES.items()))
def test_removed_module_raises_import_error(old: str, new: str) -> None:
    with pytest.raises(ImportError):
        importlib.import_module(old)
    importlib.import_module(new)
