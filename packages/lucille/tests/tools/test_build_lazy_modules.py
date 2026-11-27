"""R16: lazy exports go through lucille.core.lazy, and the Nuitka binary
carries every module they import by name."""

from __future__ import annotations

import importlib
import importlib.util
import warnings
from pathlib import Path
from types import ModuleType

import pytest

pytestmark = pytest.mark.unit

PACKAGE = Path(__file__).resolve().parents[2]
SRC = PACKAGE / "src"


def _module() -> ModuleType:
    spec = importlib.util.spec_from_file_location(
        "lazy_modules", PACKAGE / "packaging" / "lazy_modules.py"
    )
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def _declaring_module(path: str) -> str:
    dotted = "lucille." + path.removesuffix(".py").replace("/", ".")
    return dotted.removesuffix(".__init__")


TARGETS, PROBLEMS = _module().read(SRC)
DECLARING = sorted({_declaring_module(t.path) for t in TARGETS})


def test_every_map_is_readable() -> None:
    assert PROBLEMS == []
    assert len(DECLARING) >= 6


def test_flags_cover_every_target_module() -> None:
    flags = _module().flags(SRC)
    assert flags == sorted(set(flags))
    assert {f.removeprefix("--include-module=") for f in flags} == {
        t.module for t in TARGETS
    }
    # One of each kind: a package root, an if-chain turned map.
    assert "--include-module=lucille.cobol.parser" in flags
    assert "--include-module=lucille.cobol.analysis.dead_code" in flags


def test_build_script_passes_the_flags() -> None:
    script = (PACKAGE / "scripts" / "build_executable.sh").read_text()
    # Captured into a variable first, so `set -e` stops the build when the
    # reader fails (a failure inside `< <(...)` goes unnoticed).
    assert 'LAZY_OUT="$(python packaging/lazy_modules.py)"' in script
    assert '"${LAZY_FLAGS[@]}"' in script
    assert "< <(python packaging" not in script


def _read_one(tmp_path: Path, source: str) -> tuple[list, list[str]]:
    module = tmp_path / "src" / "lucille" / "demo" / "mod.py"
    module.parent.mkdir(parents=True)
    module.write_text(source, encoding="utf-8")
    return _module().read(tmp_path / "src")


def test_reader_follows_any_local_name(tmp_path: Path) -> None:
    targets, problems = _read_one(
        tmp_path,
        "from lucille.core.lazy import lazy_exports as _lz\n"
        "_M = {'A': '.impl', 'B': 'lucille.demo.other:C'}\n"
        "__getattr__ = _lz(globals(), _M, deprecated={'D': ('.x', 'msg')})[0]\n",
    )
    assert problems == []
    assert [(t.name, t.module, t.deprecated) for t in targets] == [
        ("A", "lucille.demo.impl", False),
        ("B", "lucille.demo.other", False),
        ("D", "lucille.demo.x", True),
    ]


@pytest.mark.parametrize(
    "source",
    [
        "from lucille.core.lazy import lazy_exports\n"
        "__getattr__ = lazy_exports(globals(), dict(A='.impl'))[0]\n",
        "from lucille.core import lazy\n"
        "__getattr__ = lazy.lazy_exports(globals(), {'A': '.impl'})[0]\n",
        "from lucille.core.lazy import lazy_exports\n",
    ],
)
def test_reader_reports_what_it_cannot_follow(tmp_path: Path, source: str) -> None:
    targets, problems = _read_one(tmp_path, source)
    assert targets == []
    assert len(problems) == 1


def test_no_hand_written_getattr_where_the_helper_is_used() -> None:
    for path in {t.path for t in TARGETS}:
        text = (SRC / "lucille" / path).read_text(encoding="utf-8")
        assert "def __getattr__" not in text, path


@pytest.mark.parametrize("name", DECLARING)
def test_every_exported_name_resolves(name: str) -> None:
    module = importlib.import_module(name)
    exports = [t for t in TARGETS if _declaring_module(t.path) == name]
    with warnings.catch_warnings():
        warnings.simplefilter("error")
        for export in getattr(module, "__all__", ()):
            getattr(module, export)
        for target in exports:
            if not target.deprecated:
                getattr(module, target.name)
    for target in exports:
        if target.deprecated:
            with pytest.warns(DeprecationWarning):
                getattr(module, target.name)
