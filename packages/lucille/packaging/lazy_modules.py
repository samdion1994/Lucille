"""The Nuitka ``--include-module`` flags for every lazy export's module.

Nuitka follows static imports only. A name a module re-exports through
:func:`lucille.core.lazy.lazy_exports` is imported by a string on first use,
so the module that defines it would be left out of the binary unless some
other code imports it statically. ``scripts/build_executable.sh`` takes one
flag per target module from here; the targets are read from the source (the
maps given to ``lazy_exports`` are dict literals), so nothing is imported.

Run from ``packages/lucille``; prints one flag per line.
``tests/tools/test_build_lazy_modules.py`` checks the reader, and
``tests/test_public_imports.py`` uses it to keep every target inside its own
subpackage.
"""

from __future__ import annotations

import ast
import importlib.util
import sys
from pathlib import Path
from typing import NamedTuple

_HELPER = "lazy_exports"
_HELPER_MODULE = "lucille.core.lazy"


class Target(NamedTuple):
    """One lazy export: where it is declared, its name and the module it
    imports."""

    path: str  # below src/lucille, posix
    line: int
    name: str
    module: str  # absolute
    deprecated: bool


def _module_name(src: Path, path: Path) -> tuple[str, str]:
    """The dotted name of *path* below *src*, and the package relative
    targets resolve against."""
    parts = list(path.relative_to(src).with_suffix("").parts)
    if parts[-1] == "__init__":
        parts.pop()
        name = ".".join(parts)
        return name, name
    name = ".".join(parts)
    return name, name.rpartition(".")[0]


def _helper_names(tree: ast.AST) -> set[str]:
    """The local names a module binds ``lucille.core.lazy.lazy_exports`` to."""
    names = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.ImportFrom) and node.module == _HELPER_MODULE:
            names |= {a.asname or a.name for a in node.names if a.name == _HELPER}
    return names


def _helper_calls(tree: ast.AST, names: set[str]) -> list[ast.Call]:
    return [
        node
        for node in ast.walk(tree)
        if isinstance(node, ast.Call)
        and isinstance(node.func, ast.Name)
        and node.func.id in names
    ]


def _module_dicts(tree: ast.Module) -> dict[str, ast.Dict]:
    """Module-level ``NAME = {...}`` / ``NAME: T = {...}`` bindings."""
    found = {}
    for node in tree.body:
        if isinstance(node, ast.Assign) and isinstance(node.value, ast.Dict):
            for target in node.targets:
                if isinstance(target, ast.Name):
                    found[target.id] = node.value
        elif (
            isinstance(node, ast.AnnAssign)
            and isinstance(node.target, ast.Name)
            and isinstance(node.value, ast.Dict)
        ):
            found[node.target.id] = node.value
    return found


def _map_arg(call: ast.Call, position: int, keyword: str) -> ast.expr | None:
    """The argument passed as *keyword*, or at *position* (-1: keyword only)."""
    for kw in call.keywords:
        if kw.arg == keyword:
            return kw.value
    return call.args[position] if 0 <= position < len(call.args) else None


def _strings(
    value: ast.expr | None, dicts: dict[str, ast.Dict]
) -> list[tuple[str, str]] | None:
    """The (name, target) pairs of one map argument, or None when it is not
    a literal the reader can follow."""
    if value is None:
        return []
    if isinstance(value, ast.Name):
        if value.id not in dicts:
            return None
        value = dicts[value.id]
    if not isinstance(value, ast.Dict):
        return None
    found = []
    for key, item in zip(value.keys, value.values, strict=True):
        if not (isinstance(key, ast.Constant) and isinstance(key.value, str)):
            return None
        if isinstance(item, ast.Tuple) and item.elts:  # deprecated: (target, msg)
            item = item.elts[0]
        if not (isinstance(item, ast.Constant) and isinstance(item.value, str)):
            return None
        found.append((key.value, item.value))
    return found


def read(src: Path) -> tuple[list[Target], list[str]]:
    """Every lazy export target under *src* (the folder holding ``lucille``),
    and a problem for each call whose maps are not literals."""
    targets: list[Target] = []
    problems: list[str] = []
    for path in sorted((src / "lucille").rglob("*.py")):
        text = path.read_text(encoding="utf-8")
        rel = path.relative_to(src / "lucille").as_posix()
        if "lazy" not in text or rel == "core/lazy.py":
            continue
        tree = ast.parse(text, filename=str(path))
        names = _helper_names(tree)
        calls = _helper_calls(tree, names)
        if not calls:
            if names or f"{_HELPER}(" in text:
                problems.append(
                    f"{rel}: calls {_HELPER} in a way the reader cannot follow "
                    f"(import it by name from {_HELPER_MODULE} and call it)"
                )
            continue
        _, package = _module_name(src, path)
        dicts = _module_dicts(tree)
        for call in calls:
            maps = {
                "exports": _map_arg(call, 1, "exports"),
                "deprecated": _map_arg(call, -1, "deprecated"),
            }
            for keyword, arg in maps.items():
                strings = _strings(arg, dicts)
                if strings is None:
                    problems.append(f"{rel}:{call.lineno}: {keyword} is not a literal")
                    continue
                for export, target in strings:
                    module = target.partition(":")[0]
                    absolute = importlib.util.resolve_name(module, package)
                    targets.append(
                        Target(
                            rel,
                            call.lineno,
                            export,
                            absolute,
                            keyword == "deprecated",
                        )
                    )
    return targets, problems


def flags(src: Path) -> list[str]:
    """One ``--include-module=MODULE`` per distinct lazy target module."""
    targets, problems = read(src)
    if problems:
        raise ValueError(f"lazy_exports maps the build cannot read: {problems}")
    return [f"--include-module={m}" for m in sorted({t.module for t in targets})]


def main() -> int:
    for flag in flags(Path("src")):
        print(flag)
    return 0


if __name__ == "__main__":
    sys.exit(main())
