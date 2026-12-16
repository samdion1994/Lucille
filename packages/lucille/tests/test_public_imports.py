"""What import-linter cannot see about imports between the subpackages.

``.importlinter`` checks the import graph of ``src/lucille``. Two things stay
outside it:

1. String imports (``importlib.import_module``, ``find_spec``,
   ``__import__``) in ``src/lucille``. A subpackage may load its own modules
   this way; naming another subpackage's module in a string hides the edge
   from the contracts, and a computed name hides it from everyone, so both
   need an entry in ``DYNAMIC_IMPORT_ALLOWED``. The maps given to
   ``lucille.core.lazy.lazy_exports`` count as string imports as well.
2. ``tests/``. Tests of one subpackage may import anything of their own
   subpackage, but only the public modules of the others (``PUBLIC``), the
   same surface the contracts give the code. Imports that predate the rule
   are listed in ``public_imports_baseline.txt``; new ones fail. Regenerate
   the baseline after removing imports with
   ``python tests/test_public_imports.py --update``.
"""

from __future__ import annotations

import ast
import importlib.util
import sys
from collections.abc import Iterator
from pathlib import Path
from types import ModuleType

PKG = Path(__file__).resolve().parents[1]
SRC = PKG / "src" / "lucille"
TESTS = PKG / "tests"
BASELINE = TESTS / "public_imports_baseline.txt"

SUBPACKAGES = {
    "asm",
    "cli",
    "cobol",
    "core",
    "defs",
    "jcl",
    "mcp",
    "mock",
    "pl1",
    "scan",
    "workspace",
}

#: Modules any test may import, besides its own subpackage's.
PUBLIC = {"lucille", "lucille.config", "lucille.cobol.ast"}
PUBLIC |= {"lucille.workspace.agent"}
PUBLIC |= {"lucille.mock.agent"}
PUBLIC |= {f"lucille.{name}" for name in SUBPACKAGES}
PUBLIC |= {f"lucille.{name}.api" for name in SUBPACKAGES}

#: String imports in ``src/lucille`` that stay, keyed by path below ``src/lucille``.
DYNAMIC_IMPORT_ALLOWED = {
    # cobol's analyzer registry loads its own analysis modules by name.
    "cobol/cli/commands/analyze.py": "registry of cobol analyzers",
    # cobol's parser loads the lucille.workspace commands for its slots when a
    # caller passed none (python -m lucille.cobol); the lucille controller passes
    # them.
    "cobol/cli/parse.py": "lucille.workspace commands when none are passed",
    # The lazy-export helper imports the targets its callers name; those
    # targets are checked by test_lazy_export_targets_stay_in_their_subpackage.
    "core/lazy.py": "lazy_exports() imports the modules its callers name",
    # The standalone binary runs a child module through its entry function
    # (no runpy under Nuitka): the few modules selfexec._ENTRIES names.
    "core/selfexec.py": "entry functions of the modules a binary child runs",
}

_LOADERS = {"import_module", "find_spec", "__import__"}


def _language(module: str) -> str | None:
    parts = module.split(".")
    if parts[0] != "lucille" or len(parts) < 2 or parts[1] not in SUBPACKAGES:
        return None
    return parts[1]


def _is_public(module: str) -> bool:
    return module in PUBLIC or module.startswith("lucille.core.")


def _resolve_from(module: str, name: str) -> str:
    """``from lucille.cobol import models`` imports the module lucille.cobol.models."""
    parent = SRC.joinpath(*module.split(".")[1:])
    # Compare names exactly: on a case-insensitive filesystem the class
    # Workspace would otherwise resolve to the module workspace.py.
    entries = {p.name: p for p in parent.iterdir()} if parent.is_dir() else {}
    if f"{name}.py" in entries or (name in entries and entries[name].is_dir()):
        return f"{module}.{name}"
    return module


def _imported_modules(tree: ast.AST) -> Iterator[str]:
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            yield from (alias.name for alias in node.names)
        elif isinstance(node, ast.ImportFrom) and node.level == 0 and node.module:
            if node.module == "lucille" or node.module.startswith("lucille."):
                for alias in node.names:
                    yield _resolve_from(node.module, alias.name)
            else:
                yield node.module
        elif isinstance(node, ast.Call) and _loader_name(node) and node.args:
            arg = node.args[0]
            if isinstance(arg, ast.Constant) and isinstance(arg.value, str):
                yield arg.value
        elif isinstance(node, ast.Call) and (target := _patch_target(node)):
            yield target


_PATCHERS = {"patch", "setattr", "delattr"}


def _patch_target(node: ast.Call) -> str | None:
    """The module a ``patch("lucille.x.y.name")``/``setattr("lucille....")`` reaches."""
    func = node.func
    name = func.attr if isinstance(func, ast.Attribute) else getattr(func, "id", None)
    if name not in _PATCHERS or not node.args:
        return None
    arg = node.args[0]
    if not (isinstance(arg, ast.Constant) and isinstance(arg.value, str)):
        return None
    if not arg.value.startswith("lucille."):
        return None
    # The last dotted part is the patched attribute; the rest names a module
    # (or a class in one, which _language/_is_public treat the same way).
    module = arg.value.rsplit(".", 1)[0]
    while module.count(".") > 1 and not _is_module(module):
        module = module.rsplit(".", 1)[0]
    return module


def _is_module(module: str) -> bool:
    path = SRC.joinpath(*module.split(".")[1:])
    return path.is_dir() or path.with_suffix(".py").is_file()


def _loader_name(node: ast.Call) -> str | None:
    func = node.func
    name = func.attr if isinstance(func, ast.Attribute) else getattr(func, "id", None)
    return name if name in _LOADERS else None


def _parse(path: Path) -> ast.AST:
    return ast.parse(path.read_text(encoding="utf-8"), filename=str(path))


def dynamic_import_problems() -> list[str]:
    problems = []
    for path in sorted(SRC.rglob("*.py")):
        rel = path.relative_to(SRC).as_posix()
        if rel in DYNAMIC_IMPORT_ALLOWED:
            continue
        own = rel.split("/")[0]
        for node in ast.walk(_parse(path)):
            if not (isinstance(node, ast.Call) and _loader_name(node) and node.args):
                continue
            arg = node.args[0]
            where = f"{rel}:{node.lineno}"
            if not (isinstance(arg, ast.Constant) and isinstance(arg.value, str)):
                problems.append(f"{where}: module name is computed")
            elif (lang := _language(arg.value)) is not None and lang != own:
                problems.append(f"{where}: string import of {arg.value}")
    return problems


def test_no_string_imports_across_subpackages() -> None:
    problems = dynamic_import_problems()
    assert not problems, (
        "import the module normally, or add the file to DYNAMIC_IMPORT_ALLOWED "
        f"with a reason: {problems}"
    )


def _lazy_modules() -> ModuleType:
    """``tools/lazy_exports_reader.py``, which reads every ``lazy_exports`` map."""
    spec = importlib.util.spec_from_file_location(
        "lazy_exports_reader", PKG / "tools" / "lazy_exports_reader.py"
    )
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def lazy_export_problems() -> list[str]:
    """``lazy_exports`` targets are string imports too: each must stay in the
    subpackage that declares it, and its map must be a literal."""
    targets, problems = _lazy_modules().read(SRC.parent)
    for target in targets:
        own = target.path.split("/")[0]
        lang = _language(target.module)
        if lang is not None and lang != own:
            problems.append(
                f"{target.path}:{target.line}: lazy export of {target.module}"
            )
    return problems


def test_lazy_export_targets_stay_in_their_subpackage() -> None:
    problems = lazy_export_problems()
    assert not problems, (
        f"import the name normally, or re-export it from its own subpackage: {problems}"
    )


def private_test_imports() -> set[str]:
    found = set()
    for path in sorted(TESTS.rglob("*.py")):
        rel = path.relative_to(TESTS)
        # A test at the top of tests/ belongs to no subpackage.
        own = rel.parts[0] if len(rel.parts) > 1 else None
        for module in _imported_modules(_parse(path)):
            lang = _language(module)
            if lang is None or lang == own or _is_public(module):
                continue
            found.add(f"{rel.as_posix()}: {module}")
    return found


def _read_baseline() -> set[str]:
    if not BASELINE.is_file():
        return set()
    lines = BASELINE.read_text(encoding="utf-8").splitlines()
    return {line for line in lines if line and not line.startswith("#")}


_BASELINE_HEADER = (
    "# Test imports of other subpackages' private modules that predate\n"
    "# tests/test_public_imports.py. Delete lines as the imports go; never add.\n"
    "# Regenerate: python tests/test_public_imports.py --update\n"
)


def test_tests_import_other_subpackages_through_public_modules() -> None:
    found = private_test_imports()
    baseline = _read_baseline()
    new = sorted(found - baseline)
    assert not new, (
        "tests may import only the public modules of another subpackage "
        f"({sorted(PUBLIC)}): {new}"
    )
    gone = sorted(baseline - found)
    assert not gone, (
        f"these entries of {BASELINE.name} no longer occur; delete them "
        f"(python tests/test_public_imports.py --update): {gone}"
    )


def test_patch_targets_count_as_imports() -> None:
    tree = ast.parse(
        "mock.patch('lucille.cobol.preprocess.foo')\n"
        "monkeypatch.setattr('lucille.jcl.parser.parse_jcl', None)\n"
        "monkeypatch.setattr(obj, 'lucille.jcl.parser')\n"
        "patch('os.path.join')\n"
    )
    assert list(_imported_modules(tree)) == [
        "lucille.cobol.preprocess",
        "lucille.jcl.parser",
    ]


if __name__ == "__main__":
    if sys.argv[1:] != ["--update"]:
        sys.exit("usage: python tests/test_public_imports.py --update")
    found = private_test_imports()
    stale_additions = found - _read_baseline() if BASELINE.is_file() else set()
    if stale_additions:
        sys.exit(f"refusing to add entries to the baseline: {sorted(stale_additions)}")
    BASELINE.write_text(
        _BASELINE_HEADER + "".join(f"{line}\n" for line in sorted(found)),
        encoding="utf-8",
        newline="\n",
    )
    print(f"{BASELINE.name}: {len(found)} entries")
