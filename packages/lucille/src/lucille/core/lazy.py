"""Module-level lazy exports (PEP 562), written once.

A package root or public API that re-exports names from its own modules
imports each module only when one of its names is first read, so importing
the package stays cheap::

    __getattr__, __dir__ = lazy_exports(
        globals(),
        {"parse_cobol": ".parser", "CobolParseError": ".plugins.errors:ParseError"},
        deprecated={"old_name": (".parser:new_name", "old_name moved to ...")},
    )

A target is ``"module"`` (the attribute of the same name) or
``"module:attribute"``; a module starting with ``.`` is relative to the
calling module's package. An export is cached in the module's globals on
first read (unless ``cache=False``), so ``unittest.mock.patch`` restores the
object it replaced. A
deprecated name warns with its message on every read and is never cached.

The export and deprecated maps must be dict literals in the call (or names
bound to one at module level): ``packaging/lazy_modules.py`` reads them from
the source to give the Nuitka build an ``--include-module`` for each target
(it follows only static imports), and ``tests/test_public_imports.py`` checks
that no target crosses into another subpackage.
"""

from __future__ import annotations

import importlib
import importlib.util
import warnings
from collections.abc import Callable, Mapping
from typing import Any


def _load(target: str, default_attr: str, package: str | None) -> Any:
    module, _, attr = target.partition(":")
    return getattr(importlib.import_module(module, package), attr or default_attr)


def lazy_exports(
    module_globals: dict[str, Any],
    exports: Mapping[str, str] | None = None,
    *,
    deprecated: Mapping[str, tuple[str, str]] | None = None,
    submodules: bool = False,
    cache: bool = True,
    dir_globals: bool = True,
) -> tuple[Callable[[str], Any], Callable[[], list[str]]]:
    """A module's ``__getattr__`` and ``__dir__`` for lazy re-exports.

    Args:
        module_globals: The calling module's ``globals()``.
        exports: Name -> target, imported on first read and cached.
        deprecated: Old name -> (target, warning message); warns with a
            ``DeprecationWarning`` on every read, pointing at the reader.
        submodules: A package also resolves any other name that is one of
            its submodules (importing it), for code that reaches a submodule
            as an attribute without importing it first.
        cache: Keep each export in the module's globals after its first
            read. False looks it up again on every read, so a test that
            patches the defining module is seen through the re-export.
        dir_globals: ``dir()`` lists the module's globals besides
            ``__all__``; False lists ``__all__`` alone.

    Returns:
        ``(__getattr__, __dir__)``, to bind at module level. A module that
        keeps the default ``dir()`` binds only the first.
    """
    name = module_globals["__name__"]
    package = module_globals.get("__package__") or name.rpartition(".")[0]
    targets = dict(exports or {})
    moved = dict(deprecated or {})

    def __getattr__(attr: str) -> Any:
        if attr in moved:
            new_home, message = moved[attr]
            warnings.warn(message, DeprecationWarning, stacklevel=2)
            return _load(new_home, attr, package)
        target = targets.get(attr)
        if target is not None:
            value = _load(target, attr, package)
        elif (
            submodules
            and not attr.startswith("__")
            and importlib.util.find_spec(f"{name}.{attr}") is not None
        ):
            value = importlib.import_module(f"{name}.{attr}")
        else:
            raise AttributeError(f"module {name!r} has no attribute {attr!r}")
        if cache:
            module_globals[attr] = value
        return value

    def __dir__() -> list[str]:
        names = set(module_globals.get("__all__", ()))
        if dir_globals:
            names |= set(module_globals)
        return sorted(names)

    return __getattr__, __dir__
