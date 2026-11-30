"""Unit tests for the Nuitka one-file binary builder (scripts/build_executable.py)."""

from __future__ import annotations

import importlib.util
import sys
from pathlib import Path
from types import ModuleType
from unittest.mock import MagicMock

import pytest

pytestmark = pytest.mark.unit

SCRIPT = Path(__file__).resolve().parents[2] / "scripts" / "build_executable.py"


def _load_script() -> ModuleType:
    spec = importlib.util.spec_from_file_location("lucille_build_executable", SCRIPT)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


@pytest.mark.parametrize(
    ("platform_name", "machine", "expected"),
    [
        ("linux", "x86_64", "lu-linux-x64"),
        ("linux", "aarch64", "lu-linux-arm64"),
        ("darwin", "arm64", "lu-macos-arm64"),
        ("darwin", "x86_64", "lu-macos-x64"),
        ("win32", "AMD64", "lu-windows-x64.exe"),
    ],
)
def test_default_binary_name(
    monkeypatch: pytest.MonkeyPatch,
    platform_name: str,
    machine: str,
    expected: str,
) -> None:
    mod = _load_script()
    monkeypatch.setattr(sys, "platform", platform_name)
    monkeypatch.setattr(mod.platform, "machine", lambda: machine)
    assert mod.default_binary_name() == expected


def test_nuitka_command_includes_lucille_and_excludes_optional_extras(
    tmp_path: Path,
) -> None:
    mod = _load_script()
    entry = tmp_path / "entry.py"
    cmd = mod._nuitka_command(entry, tmp_path / "dist", "lu-linux-x64", "2.1.0")
    assert "--onefile" in cmd
    assert "--include-package=lucille" in cmd
    assert "--include-package-data=lucille" in cmd
    assert "--nofollow-import-to=mcp" in cmd
    assert "--nofollow-import-to=pytest" in cmd
    assert "--product-version=2.1.0" in cmd
    assert cmd[-1] == str(entry)


def test_smoke_test_checks_version_and_fails_on_nonzero(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    mod = _load_script()
    binary = tmp_path / "lu"
    ok = MagicMock(returncode=0, stdout="lucille 2.1.0\n", stderr="")
    monkeypatch.setattr(mod.subprocess, "run", lambda *a, **kw: ok)
    mod.smoke_test(binary, "2.1.0")

    bad_ver = MagicMock(returncode=0, stdout="lucille 0.0.0\n", stderr="")
    monkeypatch.setattr(mod.subprocess, "run", lambda *a, **kw: bad_ver)
    with pytest.raises(RuntimeError, match="Expected version"):
        mod.smoke_test(binary, "2.1.0")

    fail = MagicMock(returncode=2, stdout="", stderr="boom")
    monkeypatch.setattr(mod.subprocess, "run", lambda *a, **kw: fail)
    with pytest.raises(RuntimeError, match="Smoke test failed"):
        mod.smoke_test(binary, "2.1.0")
