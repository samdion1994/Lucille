"""No program lookup in lucille mock searches the current folder. On Windows
shutil.which searches it before PATH, even with path=, so a cobc.cmd or
gcov.cmd in the project lucille mock runs from would run. git and docker are
spawned by absolute path for the same reason: given a bare name, subprocess
looks in the current folder too (CreateProcess on Windows), and so does a
".", empty or relative PATH entry everywhere (#482)."""

from __future__ import annotations

import os
import stat
import subprocess
import sys
from dataclasses import dataclass
from pathlib import Path

import pytest

from lucille.mock.jobstream import app_diff
from lucille.mock.project import affected
from lucille.mock.runner import logs
from lucille.mock.runtime import docker_toolchain, native_toolchain
from lucille.mock.runtime.docker_toolchain import DockerNotAvailableError

_WINDOWS = sys.platform == "win32"


@dataclass
class _Planted:
    project: Path
    empty: Path
    marker: Path


def _write_program(path: Path, body: str) -> None:
    path.write_text(body, encoding="ascii")
    path.chmod(path.stat().st_mode | stat.S_IEXEC)


@pytest.fixture
def planted(tmp_path, monkeypatch) -> _Planted:
    """The current folder holds cobc, gcov, gdb and gcc that record their run
    in a marker file; PATH names only an empty folder."""
    project = tmp_path / "project"
    project.mkdir()
    empty = tmp_path / "empty"
    empty.mkdir()
    marker = tmp_path / "ran.txt"
    for name in ("cobc", "gcov", "gdb", "gcc"):
        if _WINDOWS:
            _write_program(project / f"{name}.cmd", f'@echo {name}>> "{marker}"\r\n')
            (project / f"{name}.exe").write_bytes(b"")
        else:
            _write_program(project / name, f'#!/bin/sh\necho {name} >> "{marker}"\n')
    monkeypatch.chdir(project)
    monkeypatch.setenv("PATH", str(empty))
    monkeypatch.delenv("NoDefaultCurrentDirectoryInExePath", raising=False)
    monkeypatch.delenv(native_toolchain.HOME_ENV, raising=False)
    monkeypatch.delenv("LUCILLE_MOCK_GCOV", raising=False)
    return _Planted(project, empty, marker)


def test_path_home_ignores_a_cobc_in_the_current_folder(planted):
    assert native_toolchain._path_home() is None


def test_gcov_and_gdb_in_the_current_folder_are_not_resolved(planted):
    env = {"PATH": str(planted.empty)}
    assert native_toolchain._resolve("gcov", env) is None
    assert native_toolchain._resolve("gdb", env) is None
    assert native_toolchain._gcov_program(env) is None


def test_run_gcov_without_gcov_fails_and_spawns_nothing(planted, tmp_path, monkeypatch):
    home = tmp_path / "gnucobol"
    (home / "bin").mkdir(parents=True)
    monkeypatch.setattr(native_toolchain, "_require_home", lambda: home)

    def spawned(*_args, **_kwargs):
        raise AssertionError("gcov must not be spawned by a bare name")

    monkeypatch.setattr(native_toolchain, "_run", spawned)
    build = tmp_path / "build"
    build.mkdir()
    (build / "PROG.gcda").write_bytes(b"")
    result = native_toolchain.run_gcov(build / "PROG.c")
    assert not result.success
    assert "gcov is not on PATH" in result.stderr
    assert not planted.marker.exists()


def test_c_compiler_check_ignores_a_gcc_in_the_current_folder(
    planted, tmp_path, monkeypatch
):
    home = tmp_path / "gnucobol"
    (home / "bin").mkdir(parents=True)
    monkeypatch.setenv("COB_CC", "gcc")
    monkeypatch.setattr(native_toolchain, "_cobc_info", lambda _home: {})
    with pytest.raises(native_toolchain.ToolchainNotAvailableError, match="gcc"):
        native_toolchain._check_c_compiler(home)


def test_job_log_never_runs_a_cobc_in_the_current_folder(planted):
    # Windows tries .exe before .cmd; the empty cobc.exe would fail to start
    # and hide whether the cobc.cmd ran.
    (planted.project / "cobc.exe").unlink(missing_ok=True)
    assert logs._cobc_version() is None
    assert not planted.marker.exists()


def test_job_log_reads_the_cobc_on_path(planted, tmp_path, monkeypatch):
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    if _WINDOWS:
        _write_program(bin_dir / "cobc.cmd", "@echo cobc (GnuCOBOL) 3.2.0\r\n")
    else:
        _write_program(bin_dir / "cobc", "#!/bin/sh\necho 'cobc (GnuCOBOL) 3.2.0'\n")
    monkeypatch.setenv("PATH", str(bin_dir))
    assert logs._cobc_version() == "cobc (GnuCOBOL) 3.2.0"
    assert not planted.marker.exists()


# --- git and docker (#482) ---------------------------------------------------


@dataclass
class _Tools:
    project: Path
    bin: Path
    marker: Path


def _echo_program(folder: Path, name: str, line: str) -> None:
    if _WINDOWS:
        _write_program(folder / f"{name}.cmd", f"@echo {line}\r\n")
    else:
        _write_program(folder / name, f"#!/bin/sh\necho '{line}'\n")


@pytest.fixture
def tools_on_path(tmp_path, monkeypatch) -> _Tools:
    """git and docker in an absolute PATH folder print that folder; the
    copies planted in the current folder, which PATH also names as ".",
    record their run in a marker file. On Windows an empty git.exe and
    docker.exe stand in the current folder as well: CreateProcess, given a
    bare name, tries the current folder's .exe first."""
    project = tmp_path / "project"
    project.mkdir()
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    marker = tmp_path / "ran.txt"
    for name in ("git", "docker"):
        _echo_program(bin_dir, name, str(bin_dir))
        if _WINDOWS:
            _write_program(project / f"{name}.cmd", f'@echo {name}>> "{marker}"\r\n')
            (project / f"{name}.exe").write_bytes(b"")
        else:
            _write_program(project / name, f'#!/bin/sh\necho {name} >> "{marker}"\n')
    monkeypatch.chdir(project)
    monkeypatch.setenv("PATH", os.pathsep.join([".", str(bin_dir)]))
    monkeypatch.delenv("NoDefaultCurrentDirectoryInExePath", raising=False)
    return _Tools(project, bin_dir, marker)


def test_git_helpers_run_the_git_on_path_not_a_planted_one(tools_on_path):
    expected = tools_on_path.bin.resolve()
    assert affected.git_toplevel(tools_on_path.project) == expected
    top = app_diff.git_top(tools_on_path.project)
    assert top is not None and top.resolve() == expected
    assert not tools_on_path.marker.exists()


def test_docker_cli_on_path_runs_not_a_planted_one(tools_on_path):
    done = docker_toolchain._docker("info")
    assert Path(done.stdout.strip()).resolve() == tools_on_path.bin.resolve()
    assert not tools_on_path.marker.exists()


def test_without_git_or_docker_on_path_nothing_planted_runs(tools_on_path, monkeypatch):
    monkeypatch.setenv("PATH", ".")
    assert affected.git_toplevel(tools_on_path.project) is None
    with pytest.raises(FileNotFoundError, match="git is not on PATH"):
        app_diff.git_top(tools_on_path.project)
    with pytest.raises(DockerNotAvailableError, match="docker is not on PATH"):
        docker_toolchain._docker("info")
    assert not tools_on_path.marker.exists()


def test_restore_base_checks_out_with_the_git_on_path(tmp_path, monkeypatch):
    real = "/abs/bin/git"
    seen: list[list[str]] = []

    def fake_run(argv, **_kwargs):
        seen.append(argv)
        return subprocess.CompletedProcess(argv, 0, "", "")

    tree = tmp_path / "tree"
    (tree / ".git").mkdir(parents=True)
    (tree / ".git" / "index").write_bytes(b"")
    monkeypatch.setattr(app_diff, "find_executable", lambda name, exclude=(): real)
    monkeypatch.setattr(app_diff.subprocess, "run", fake_run)
    monkeypatch.setattr(app_diff, "_private_index", lambda _tree, _index: {})
    assert app_diff.restore_base(tree, "HEAD", []) is None
    assert seen and all(argv[0] == real for argv in seen)


def test_every_docker_exec_spawns_the_resolved_cli(tmp_path, monkeypatch):
    real = "/abs/bin/docker"
    work = tmp_path / "work"
    source = work / "lucille-mock-x" / "PROG.cbl"
    source.parent.mkdir(parents=True)
    source.write_text("       PROGRAM-ID. PROG.\n")
    binary = source.parent / "PROG"
    binary.write_text("")
    (source.parent / "PROG.gcda").write_bytes(b"")
    seen: list[list[str]] = []

    def fake_run(argv, **_kwargs):
        seen.append(argv)
        return subprocess.CompletedProcess(argv, 1, b"", b"")

    class FakePopen:
        def __init__(self, argv, **_kwargs):
            seen.append(argv)

    monkeypatch.setattr(docker_toolchain, "_docker_program", lambda: real)
    monkeypatch.setattr(docker_toolchain, "WORK_ROOT", work)
    monkeypatch.setattr(docker_toolchain.subprocess, "run", fake_run)
    monkeypatch.setattr(docker_toolchain.subprocess, "Popen", FakePopen)
    monkeypatch.setattr(docker_toolchain, "_exec_binary", fake_run)
    docker_toolchain.compile_source(source)
    docker_toolchain.run_binary(binary, timeout_seconds=5)
    docker_toolchain.run_gcov(source)
    docker_toolchain.start_gdb_session(binary)
    assert len(seen) == 4
    assert all(argv[0] == real for argv in seen)


def test_without_docker_the_exec_steps_fail_cleanly(
    tools_on_path, tmp_path, monkeypatch
):
    work = tmp_path / "work"
    source = work / "lucille-mock-x" / "PROG.cbl"
    source.parent.mkdir(parents=True)
    source.write_text("       PROGRAM-ID. PROG.\n")
    binary = source.parent / "PROG"
    binary.write_text("")
    (source.parent / "PROG.gcda").write_bytes(b"")
    monkeypatch.setattr(docker_toolchain, "WORK_ROOT", work)
    monkeypatch.setenv("PATH", ".")
    compiled = docker_toolchain.compile_source(source)
    assert not compiled.success and "docker is not on PATH" in compiled.stderr
    ran = docker_toolchain.run_binary(binary, timeout_seconds=5)
    assert ran.exit_code == docker_toolchain.NOT_FOUND_EXIT_CODE
    assert "docker is not on PATH" in ran.stderr
    gcov = docker_toolchain.run_gcov(source)
    assert not gcov.success and "docker is not on PATH" in gcov.stderr
    with pytest.raises(DockerNotAvailableError, match="docker is not on PATH"):
        docker_toolchain.start_gdb_session(binary)
    assert not tools_on_path.marker.exists()
