"""lucille.core.paths.find_executable: shutil.which without the current folder."""

from __future__ import annotations

import ntpath
import os
import shutil
import stat
import sys
from pathlib import Path

import pytest

from lucille.core import paths
from lucille.core.paths import find_executable, windows_system_program

_NAME = "lucilleprog"


def _program(folder: Path, name: str = _NAME) -> Path:
    """An executable *name* in *folder*: a .cmd on Windows, a script elsewhere."""
    folder.mkdir(parents=True, exist_ok=True)
    if sys.platform == "win32":
        path = folder / f"{name}.cmd"
        path.write_text("@exit /b 0\r\n", encoding="ascii")
    else:
        path = folder / name
        path.write_text("#!/bin/sh\nexit 0\n", encoding="ascii")
        path.chmod(path.stat().st_mode | stat.S_IEXEC)
    return path


def _same(found: str | None, expected: Path) -> bool:
    return found is not None and Path(found).resolve() == expected.resolve()


def test_a_program_on_path_is_found_as_an_absolute_path(tmp_path, monkeypatch):
    program = _program(tmp_path / "bin")
    monkeypatch.chdir(tmp_path)
    found = find_executable(_NAME, str(tmp_path / "bin"))
    assert found is not None and os.path.isabs(found)
    assert _same(found, program)


def test_a_program_in_the_current_folder_is_not_found(tmp_path, monkeypatch):
    project = tmp_path / "project"
    _program(project)
    empty = tmp_path / "empty"
    empty.mkdir()
    monkeypatch.chdir(project)
    monkeypatch.delenv("NoDefaultCurrentDirectoryInExePath", raising=False)
    if sys.platform == "win32":
        # What this guards against: which() searches the current folder first.
        assert shutil.which(_NAME, path=str(empty)) is not None
    assert find_executable(_NAME, str(empty)) is None


def test_the_current_folder_on_path_is_skipped_for_a_later_folder(
    tmp_path, monkeypatch
):
    project = tmp_path / "project"
    _program(project)
    real = _program(tmp_path / "bin")
    monkeypatch.chdir(project)
    search = os.pathsep.join([str(project), str(tmp_path / "bin")])
    assert _same(find_executable(_NAME, search), real)


def test_empty_and_relative_entries_are_skipped(tmp_path, monkeypatch):
    project = tmp_path / "project"
    _program(project)
    _program(project / "sub")
    monkeypatch.chdir(project)
    assert find_executable(_NAME, os.pathsep.join(["", ".", "sub"])) is None


def test_a_quoted_entry_is_searched(tmp_path):
    real = _program(tmp_path / "bin")
    assert _same(find_executable(_NAME, f'"{tmp_path / "bin"}"'), real)


def test_a_match_inside_an_excluded_folder_is_skipped(tmp_path):
    repo = tmp_path / "repo"
    _program(repo / "tools")
    real = _program(tmp_path / "bin")
    search = os.pathsep.join([str(repo / "tools"), str(tmp_path / "bin")])
    assert _same(find_executable(_NAME, search, exclude=[repo]), real)
    assert find_executable(_NAME, str(repo / "tools"), exclude=[repo]) is None


def test_path_defaults_to_the_environment(tmp_path, monkeypatch):
    real = _program(tmp_path / "bin")
    monkeypatch.setenv("PATH", str(tmp_path / "bin"))
    assert _same(find_executable(_NAME), real)


def test_a_name_with_a_folder_part_is_looked_up_as_given(tmp_path, monkeypatch):
    real = _program(tmp_path / "bin")
    monkeypatch.setenv("PATH", str(tmp_path / "nowhere"))
    assert _same(find_executable(str(tmp_path / "bin" / _NAME)), real)
    monkeypatch.chdir(tmp_path)
    assert _same(find_executable(os.path.join("bin", _NAME)), real)


def test_windows_system_program_is_under_system32():
    found = windows_system_program("taskkill")
    assert ntpath.isabs(found)
    assert ntpath.basename(found) == "taskkill.exe"
    assert ntpath.basename(ntpath.dirname(found)).lower() == "system32"


@pytest.mark.skipif(sys.platform != "win32", reason="GetSystemDirectoryW")
@pytest.mark.parametrize("root", [".", "Windows", "repo"])
def test_windows_system_program_ignores_a_planted_systemroot(
    tmp_path, monkeypatch, root
):
    # %SystemRoot% "." or a folder of the checkout would name its taskkill.exe
    (tmp_path / "repo" / "System32").mkdir(parents=True)
    (tmp_path / "repo" / "System32" / "taskkill.exe").write_bytes(b"")
    monkeypatch.chdir(tmp_path)
    real = windows_system_program("taskkill")
    planted = str(tmp_path / "repo") if root == "repo" else root
    monkeypatch.setenv("SystemRoot", planted)
    found = windows_system_program("taskkill")
    assert found == real
    assert os.path.isfile(found)
    assert not Path(found).resolve().is_relative_to(tmp_path.resolve())


def test_windows_system_program_falls_back_to_an_absolute_systemroot(monkeypatch):
    monkeypatch.setattr(paths, "_system_directory", lambda: None)
    monkeypatch.setenv("SystemRoot", "D:\\WinRoot")
    assert windows_system_program("taskkill") == r"D:\WinRoot\System32\taskkill.exe"


@pytest.mark.parametrize("root", [None, "", ".", "Windows", "\\Windows", "C:Windows"])
def test_windows_system_program_fallback_refuses_a_relative_systemroot(
    monkeypatch, root
):
    monkeypatch.setattr(paths, "_system_directory", lambda: None)
    if root is None:
        monkeypatch.delenv("SystemRoot", raising=False)
    else:
        monkeypatch.setenv("SystemRoot", root)
    assert windows_system_program("taskkill") == r"C:\Windows\System32\taskkill.exe"


@pytest.mark.skipif(sys.platform != "win32", reason="a drive-letter current folder")
def test_windows_system_program_fallback_refuses_a_systemroot_in_the_current_folder(
    tmp_path, monkeypatch
):
    monkeypatch.setattr(paths, "_system_directory", lambda: None)
    monkeypatch.chdir(tmp_path)
    monkeypatch.setenv("SystemRoot", str(tmp_path / "repo"))
    assert windows_system_program("taskkill") == r"C:\Windows\System32\taskkill.exe"
