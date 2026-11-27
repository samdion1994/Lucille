"""The git that ``lint --changed-since`` and ``check edits`` start is the one on
PATH, by its absolute path (#482): a bare ``git`` is also looked up in the
current folder (CreateProcess on Windows) and in empty or relative PATH
entries, so a git planted in the checkout would run."""

from __future__ import annotations

import os
import stat
import sys
from pathlib import Path

import pytest

from lucille.cobol.cli import _changed_files
from lucille.cobol.cli.commands import check

_WINDOWS = sys.platform == "win32"


def _write(path: Path, body: str) -> None:
    path.write_text(body, encoding="ascii")
    path.chmod(path.stat().st_mode | stat.S_IEXEC)


@pytest.fixture
def planted(tmp_path, monkeypatch) -> tuple[Path, Path, Path]:
    """A git in an absolute PATH folder prints that folder; one planted in
    the current folder (also on PATH as ".") writes a marker file."""
    project = tmp_path / "project"
    project.mkdir()
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    marker = tmp_path / "ran.txt"
    if _WINDOWS:
        _write(bin_dir / "git.cmd", f"@echo {bin_dir}\r\n")
        _write(project / "git.cmd", f'@echo git>> "{marker}"\r\n')
        (project / "git.exe").write_bytes(b"")
    else:
        _write(bin_dir / "git", f"#!/bin/sh\necho '{bin_dir}'\n")
        _write(project / "git", f'#!/bin/sh\necho git >> "{marker}"\n')
    monkeypatch.chdir(project)
    monkeypatch.setenv("PATH", os.pathsep.join([".", str(bin_dir)]))
    monkeypatch.delenv("NoDefaultCurrentDirectoryInExePath", raising=False)
    return project, bin_dir, marker


def test_changed_files_runs_the_git_on_path(planted):
    project, bin_dir, marker = planted
    out = _changed_files._git(["rev-parse", "--show-toplevel"])
    assert Path(out.strip()).resolve() == bin_dir.resolve()
    out = _changed_files._git(["rev-parse", "--show-toplevel"], cwd=str(project))
    assert Path(out.strip()).resolve() == bin_dir.resolve()
    assert not marker.exists()


def test_check_runs_the_git_on_path(planted):
    project, bin_dir, marker = planted
    out = check._git(["rev-parse", "--show-toplevel"], str(project))
    assert Path(out.decode().strip()).resolve() == bin_dir.resolve()
    assert not marker.exists()


def test_without_git_on_path_nothing_planted_runs(planted, monkeypatch):
    project, _bin, marker = planted
    monkeypatch.setenv("PATH", ".")
    with pytest.raises(_changed_files.ChangedFilesError, match="not on PATH"):
        _changed_files._git(["rev-parse", "--show-toplevel"])
    with pytest.raises(check.CheckError, match="not on PATH"):
        check._git(["rev-parse", "--show-toplevel"], str(project))
    assert not marker.exists()
