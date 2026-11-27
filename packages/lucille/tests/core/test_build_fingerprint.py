"""#61: the on-disk caches key on the running code, not on __version__."""

from __future__ import annotations

import os
import sys
import types
from pathlib import Path

import pytest

from lucille.core import build_fingerprint as fp

pytestmark = pytest.mark.unit


def _tree(root: Path) -> Path:
    package = root / "lucille"
    (package / "core").mkdir(parents=True)
    (package / "__init__.py").write_text("x = 1\n")
    (package / "core" / "a.py").write_text("y = 2\n")
    (package / "data.cpy").write_text("not python\n")
    return package


def test_an_edit_changes_both_fingerprints(tmp_path: Path) -> None:
    package = _tree(tmp_path)
    content, stat = fp.content_fingerprint(package), fp.stat_fingerprint(package)
    target = package / "core" / "a.py"
    target.write_text("y = 3\n")
    os.utime(target, ns=(1, 1))
    assert fp.content_fingerprint(package) != content
    assert fp.stat_fingerprint(package) != stat


def test_data_files_count_but_bytecode_and_the_baked_file_do_not(
    tmp_path: Path,
) -> None:
    package = _tree(tmp_path)
    before = fp.content_fingerprint(package)
    (package / "__pycache__").mkdir()
    (package / "__pycache__" / "a.cpython-313.pyc").write_bytes(b"\0")
    (package / "_build_info.py").write_text('BUILD_FINGERPRINT = "x"\n')
    assert fp.content_fingerprint(package) == before
    (package / "data.cpy").write_text("changed\n")
    assert fp.content_fingerprint(package) != before
    assert fp.stat_fingerprint(package) != fp.stat_fingerprint(_tree(tmp_path / "b"))


def test_a_baked_fingerprint_wins(monkeypatch: pytest.MonkeyPatch) -> None:
    module = types.ModuleType("lucille._build_info")
    module.BUILD_FINGERPRINT = "build-abc"  # type: ignore[attr-defined]
    monkeypatch.setitem(sys.modules, "lucille._build_info", module)
    fp.build_fingerprint.cache_clear()
    try:
        assert fp.baked_fingerprint() == "build-abc"
        assert fp.build_fingerprint() == "build-abc"
    finally:
        fp.build_fingerprint.cache_clear()


def test_a_checkout_hashes_its_sources(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setitem(sys.modules, "lucille._build_info", None)  # ImportError
    fp.build_fingerprint.cache_clear()
    try:
        assert fp.baked_fingerprint() is None
        assert fp.build_fingerprint() == "src-" + fp.stat_fingerprint()
    finally:
        fp.build_fingerprint.cache_clear()


def test_build_info_source_round_trips(tmp_path: Path, capsys) -> None:
    namespace: dict[str, object] = {}
    exec(fp.build_info_source("build-123"), namespace)
    assert namespace["BUILD_FINGERPRINT"] == "build-123"
    assert fp.main() == 0
    out = capsys.readouterr().out
    assert 'BUILD_FINGERPRINT = "build-' in out
