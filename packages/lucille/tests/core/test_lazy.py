"""lucille.core.lazy: one helper for module-level lazy exports (PEP 562)."""

from __future__ import annotations

import sys
import types
import warnings
from collections.abc import Iterator

import pytest

from lucille.core.lazy import lazy_exports

pytestmark = pytest.mark.unit


@pytest.fixture
def pkg() -> Iterator[types.ModuleType]:
    """A throwaway package ``_lazy_pkg`` with a submodule ``_lazy_pkg.impl``."""
    package = types.ModuleType("_lazy_pkg")
    package.__package__ = "_lazy_pkg"
    package.__path__ = []
    impl = types.ModuleType("_lazy_pkg.impl")
    impl.VALUE = object()
    impl.OTHER = object()
    sys.modules["_lazy_pkg"] = package
    sys.modules["_lazy_pkg.impl"] = impl
    yield package
    del sys.modules["_lazy_pkg"], sys.modules["_lazy_pkg.impl"]


def test_export_resolves_relative_target_and_caches(pkg: types.ModuleType) -> None:
    getattr_, _ = lazy_exports(vars(pkg), {"VALUE": ".impl"})
    impl = sys.modules["_lazy_pkg.impl"]
    assert getattr_("VALUE") is impl.VALUE
    assert vars(pkg)["VALUE"] is impl.VALUE


def test_module_colon_attribute_and_absolute_target(pkg: types.ModuleType) -> None:
    getattr_, _ = lazy_exports(
        vars(pkg), {"Alias": ".impl:OTHER", "Abs": "_lazy_pkg.impl:VALUE"}
    )
    impl = sys.modules["_lazy_pkg.impl"]
    assert getattr_("Alias") is impl.OTHER
    assert getattr_("Abs") is impl.VALUE


def test_cache_false_reads_again(pkg: types.ModuleType) -> None:
    getattr_, _ = lazy_exports(vars(pkg), {"VALUE": ".impl"}, cache=False)
    impl = sys.modules["_lazy_pkg.impl"]
    getattr_("VALUE")
    assert "VALUE" not in vars(pkg)
    impl.VALUE = replacement = object()
    assert getattr_("VALUE") is replacement


def test_unknown_name_raises_attribute_error(pkg: types.ModuleType) -> None:
    getattr_, _ = lazy_exports(vars(pkg), {"VALUE": ".impl"})
    with pytest.raises(AttributeError, match="'_lazy_pkg' has no attribute 'nope'"):
        getattr_("nope")


def test_deprecated_warns_every_read_at_the_reader(pkg: types.ModuleType) -> None:
    getattr_, _ = lazy_exports(
        vars(pkg), deprecated={"OLD": (".impl:VALUE", "OLD moved to VALUE")}
    )
    impl = sys.modules["_lazy_pkg.impl"]
    for _ in range(2):
        with pytest.warns(DeprecationWarning, match="OLD moved to VALUE") as record:
            assert getattr_("OLD") is impl.VALUE
        assert record[0].filename == __file__
    assert "OLD" not in vars(pkg)


def test_submodules(pkg: types.ModuleType) -> None:
    getattr_, _ = lazy_exports(vars(pkg), submodules=True)
    found = []

    def find_spec(name: str) -> object | None:
        found.append(name)
        return object() if name == "_lazy_pkg.impl" else None

    with pytest.MonkeyPatch.context() as mp:
        mp.setattr("importlib.util.find_spec", find_spec)
        assert getattr_("impl") is sys.modules["_lazy_pkg.impl"]
        with pytest.raises(AttributeError):
            getattr_("missing")
        with pytest.raises(AttributeError):
            getattr_("__path_hooks__")
    assert found == ["_lazy_pkg.impl", "_lazy_pkg.missing"]


def test_dir(pkg: types.ModuleType) -> None:
    pkg.__all__ = ["VALUE"]
    pkg.helper = 1
    _, dir_all = lazy_exports(vars(pkg), {"VALUE": ".impl"}, dir_globals=False)
    _, dir_both = lazy_exports(vars(pkg), {"VALUE": ".impl"})
    assert dir_all() == ["VALUE"]
    assert {"VALUE", "helper", "__all__"} <= set(dir_both())


def test_module_without_package_uses_its_parent() -> None:
    module = types.ModuleType("_lazy_pkg2.mod")
    impl = types.ModuleType("_lazy_pkg2.impl")
    impl.VALUE = 1
    sys.modules["_lazy_pkg2"] = types.ModuleType("_lazy_pkg2")
    sys.modules["_lazy_pkg2.impl"] = impl
    try:
        getattr_, _ = lazy_exports(vars(module), {"VALUE": ".impl"})
        with warnings.catch_warnings():
            warnings.simplefilter("error")
            assert getattr_("VALUE") == 1
    finally:
        del sys.modules["_lazy_pkg2"], sys.modules["_lazy_pkg2.impl"]
