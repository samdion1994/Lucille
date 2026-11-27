"""``lucille.cobol`` imports lazily (PEP 562).

lucille mock's hook paths read ``lucille.cobol.api``'s suffix constants and must
start fast, so importing the package, or ``api`` for a constant, must not
load the parser or the analyzers. The checks count modules in a fresh
interpreter rather than timing it, so machine load cannot flake them.
"""

from __future__ import annotations

import json
import subprocess
import sys
import warnings
from unittest import mock

import pytest

import lucille.cobol as cobol

_METADATA = {"__version__", "__author__", "__license__"}


def _cobol_modules_after(statement: str) -> set[str]:
    code = (
        "import json, sys\n"
        f"{statement}\n"
        "print(json.dumps(sorted(m for m in sys.modules "
        "if m.startswith('lucille.cobol'))))"
    )
    out = subprocess.run(
        [sys.executable, "-c", code],
        capture_output=True,
        text=True,
        check=True,
        timeout=120,
    ).stdout
    return set(json.loads(out))


class TestImportCost:
    def test_package_import_loads_no_submodule_but_the_version(self) -> None:
        assert _cobol_modules_after("import lucille.cobol") == {
            "lucille.cobol",
            "lucille.cobol._version",
        }

    def test_api_suffixes_are_cheap(self) -> None:
        loaded = _cobol_modules_after(
            "from lucille.cobol.api import COPYBOOK_SUFFIXES, SOURCE_SUFFIXES"
        )
        assert loaded == {
            "lucille.cobol",
            "lucille.cobol._version",
            "lucille.cobol.api",
            "lucille.cobol._suffixes",
        }

    def test_a_name_loads_only_its_own_module_chain(self) -> None:
        loaded = _cobol_modules_after("from lucille.cobol import SourceLocation")
        assert "lucille.cobol.parser" not in loaded
        assert "lucille.cobol.analysis" not in loaded


class TestLazyNames:
    def test_lazy_table_matches_all(self) -> None:
        names = set(cobol._LAZY) | _METADATA
        assert names == set(cobol.__all__)
        assert len(cobol.__all__) == len(set(cobol.__all__))

    @pytest.mark.parametrize("name", sorted(cobol._LAZY))
    def test_each_name_is_its_modules_object(self, name: str) -> None:
        import importlib

        module_name, _, attr = cobol._LAZY[name].partition(":")
        module = importlib.import_module(module_name, "lucille.cobol")
        assert getattr(cobol, name) is getattr(module, attr or name)

    def test_alias(self) -> None:
        assert cobol.CobolParseError is cobol.ParseError

    def test_star_import(self) -> None:
        namespace: dict[str, object] = {}
        with warnings.catch_warnings():
            warnings.simplefilter("error")
            exec("from lucille.cobol import *", namespace)
        assert set(cobol.__all__) <= set(namespace)

    def test_dir_lists_the_public_names(self) -> None:
        assert set(cobol.__all__) <= set(dir(cobol))

    def test_subpackage_reached_as_attribute(self) -> None:
        assert cobol.analysis.__name__ == "lucille.cobol.analysis"

    def test_unknown_name(self) -> None:
        with pytest.raises(AttributeError, match="no_such_name"):
            cobol.no_such_name  # noqa: B018
        assert not hasattr(cobol, "__no_such_dunder__")

    def test_patch_restores_the_original(self) -> None:
        original = cobol.parse_cobol
        with mock.patch("lucille.cobol.parse_cobol") as fake:
            from lucille.cobol import parse_cobol

            assert parse_cobol is fake
        assert cobol.parse_cobol is original
