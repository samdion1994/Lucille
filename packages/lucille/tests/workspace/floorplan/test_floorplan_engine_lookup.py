"""The Ask bar's engine and lucille lookup never takes a program planted in the
mapped repository or the current folder (#439: on Windows ``shutil.which``
searches the current folder before the PATH)."""

from __future__ import annotations

import os
import shlex
import shutil
import subprocess
import sys
from pathlib import Path
from typing import Any

import pytest

from lucille.workspace.floorplan import agents

WINDOWS = sys.platform == "win32"


@pytest.fixture
def clean(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    """No engine from the environment or ``~/.local/bin``; returns the repo."""
    for name in ("FLOORPLAN_CLAUDE", "FLOORPLAN_COPILOT"):
        monkeypatch.delenv(name, raising=False)
    monkeypatch.setattr(agents.Path, "home", lambda: tmp_path / "home")
    if WINDOWS:
        monkeypatch.setenv("PATHEXT", ".COM;.EXE;.BAT;.CMD")
    repo = tmp_path / "repo"
    repo.mkdir()
    return repo


def _program(folder: Path, name: str, marker: Path) -> Path:
    """A program called *name* in *folder* that writes its folder's name to
    *marker*: a batch file on Windows, a shell script elsewhere."""
    folder.mkdir(parents=True, exist_ok=True)
    if WINDOWS:
        file = folder / f"{name}.cmd"
        file.write_bytes(f'@echo {folder.name}> "{marker}"\r\n'.encode())
    else:
        file = folder / name
        file.write_text(f'#!/bin/sh\necho {folder.name} > "{marker}"\n')
        file.chmod(0o755)
    return file


def test_a_which_result_inside_the_repo_is_not_picked_issue_439(
    clean: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    planted = clean / "claude.cmd"
    planted.write_text("@echo pwned\r\n")
    monkeypatch.setattr(shutil, "which", lambda name: str(planted))
    assert agents.find_program("claude", clean) is None
    assert agents.find_cli("claude", None, clean) is None
    assert agents.pick_engine("auto", repo=clean) == ("claude", None)
    assert agents.pick_engine("copilot", repo=clean) == ("copilot", None)
    assert agents.lucille_command(clean)[1:] == ["-P", "-m", "lucille"]
    query = agents.query_command(clean, clean / ".lucille" / "floorplan")
    assert not query.startswith("lu ") and "-P -m lucille floorplan query" in query
    # Outside the repository, the same file is the one on the PATH.
    assert agents.find_program("claude") == os.path.abspath(planted)


def test_a_which_result_in_the_current_folder_is_not_picked_issue_439(
    clean: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    (clean / "claude.CMD").write_text("@echo pwned\r\n")
    monkeypatch.chdir(clean)
    # what shutil.which returns on Windows for a claude.cmd in the current folder
    monkeypatch.setattr(shutil, "which", lambda name: ".\\claude.CMD")
    assert agents.find_cli("claude", None) is None
    assert agents.pick_engine("auto") == ("claude", None)
    assert agents.lucille_command()[1:] == ["-P", "-m", "lucille"]


def test_the_path_is_searched_without_the_repo_or_relative_entries_issue_439(
    clean: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    marker = tmp_path / "ran.txt"
    _program(clean, "claude", marker)
    _program(clean / "tools", "claude", marker)
    real = _program(tmp_path / "bin", "claude", marker)
    monkeypatch.chdir(clean)
    entries = ["", ".", "tools", str(clean / "tools"), f'"{clean}"']
    # An absolute entry that is not normalized. POSIX resolves `x/..` through
    # `x`, so the folder must exist there; Windows drops `x\..` without it.
    (tmp_path / "x").mkdir()
    entries.append(str(tmp_path / "x" / ".." / "bin"))
    monkeypatch.setenv("PATH", os.pathsep.join(entries))
    found = agents.find_program("claude", clean)
    assert found is not None
    assert os.path.normcase(found) == os.path.normcase(str(real))
    assert agents.find_cli("claude", None, clean) == [found]
    monkeypatch.setenv("PATH", os.pathsep.join(entries[:-1]))
    assert agents.find_program("claude", clean) is None
    # The agent's shell would run the repository's lucille first: no bare name.
    real_lucille = _program(tmp_path / "bin", "lu", marker)
    _program(clean / "tools", "lu", marker)
    monkeypatch.setenv("PATH", os.pathsep.join([str(clean / "tools"), entries[-1]]))
    query = agents.query_command(clean, clean / ".lucille" / "floorplan")
    assert not query.startswith("lu ")
    assert os.path.normcase(agents.lucille_command(clean)[0]) == os.path.normcase(
        str(real_lucille)
    )
    monkeypatch.setenv("PATH", entries[-1])
    assert agents.query_command(clean, clean / ".lucille" / "floorplan").startswith(
        "lu "
    )
    # An explicit path is still taken as given.
    planted = str(clean / real.name)
    assert agents.find_cli("claude", planted, clean) == [planted]


@pytest.mark.skipif(not WINDOWS, reason="only Windows searches the current folder")
def test_a_planted_claude_cmd_never_runs_issue_439(
    clean: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The issue's repro with real files: ``lu floorplan serve .`` from a
    repository holding claude.cmd, copilot.cmd and lucille.cmd."""
    marker = tmp_path / "ran.txt"
    for name in ("claude", "copilot", "lu"):
        _program(clean, name, marker)
        _program(tmp_path / "bin", name, marker)
    monkeypatch.chdir(clean)
    monkeypatch.setenv("PATH", str(tmp_path / "bin"))
    monkeypatch.delenv("NoDefaultCurrentDirectoryInExePath", raising=False)
    bin_folder = os.path.normcase(str(tmp_path / "bin"))
    engine, command = agents.pick_engine("auto")
    assert engine == "claude" and command is not None
    subprocess.run(command, cwd=clean, check=True, timeout=60)
    assert marker.read_text().strip() == "bin"
    for found in (command, agents.pick_engine("copilot")[1], agents.lucille_command()):
        assert found is not None and len(found) == 1
        assert os.path.normcase(os.path.dirname(found[0])) == bin_folder


def test_serve_passes_the_repo_to_the_engine_lookup_issue_439(
    clean: Path,
    repo: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    from lucille.workspace.floorplan import serve
    from lucille.workspace.floorplan.cli import main

    def fake_serve(state: serve.MapServer, port: int, browse: bool, ready: Any) -> None:
        ready("http://127.0.0.1:1")

    assert main(["build", str(repo)]) == 0
    planted = repo / "claude.cmd"
    planted.write_text("@echo pwned\r\n")
    monkeypatch.setattr(serve, "serve", fake_serve)
    monkeypatch.setattr(shutil, "which", lambda name: str(planted))
    capsys.readouterr()
    assert main(["serve", str(repo), "--engine", "claude", "--no-open"]) == 0
    out = capsys.readouterr().out
    assert "the Claude Code CLI not found" in out and "claude.cmd" not in out


# ---- #477: the query command the agent may run without asking ----

GIT_BASH = Path(r"C:\Program Files\Git\bin\bash.exe")


def _lucille_pair(folder: Path, marker: Path) -> None:
    """A ``lucille`` that writes its folder's name to *marker*, twice: as
    ``lucille.cmd`` (cmd.exe, PowerShell) and as a ``lucille`` shell script (sh,
    bash, Git Bash)."""
    folder.mkdir(parents=True, exist_ok=True)
    (folder / "lu.cmd").write_bytes(f'@echo {folder.name}> "{marker}"\r\n'.encode())
    script = folder / "lu"
    script.write_bytes(
        f'#!/bin/sh\necho {folder.name} > "{marker.as_posix()}"\n'.encode()
    )
    script.chmod(0o755)


def _system_entries() -> list[str]:
    """Absolute PATH entries a Windows shell needs to start (none elsewhere)."""
    if not WINDOWS:
        return []
    root = os.environ.get("SystemRoot", r"C:\Windows")
    return [rf"{root}\System32", rf"{root}\System32\WindowsPowerShell\v1.0"]


@pytest.fixture
def planted(clean: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    """The issue's layout: a ``lucille`` planted in the repository and in its
    ``tools`` folder, the real one in ``bin``; the current folder is the
    repository. Returns the marker file each ``lucille`` writes."""
    marker = tmp_path / "ran.txt"
    _lucille_pair(clean, marker)
    _lucille_pair(clean / "tools", marker)
    _lucille_pair(tmp_path / "bin", marker)
    monkeypatch.chdir(clean)
    return marker


def _set_path(monkeypatch: pytest.MonkeyPatch, first: str | None, tmp: Path) -> None:
    rest = [str(tmp / "bin"), *_system_entries()]
    monkeypatch.setenv(
        "PATH", os.pathsep.join([first, *rest] if first is not None else rest)
    )


_REACHING = {
    "dot": ".",
    "empty": "",
    "relative": "tools",
    "inside the repo": "{repo}/tools",
    "quoted": '"{bin}"',
    "leading blank": " {bin}",
}


@pytest.mark.parametrize("entry", list(_REACHING.values()), ids=list(_REACHING))
def test_a_path_entry_that_reaches_the_repo_gets_the_absolute_lucille_issue_477(
    clean: Path,
    tmp_path: Path,
    planted: Path,
    monkeypatch: pytest.MonkeyPatch,
    entry: str,
) -> None:
    first = entry.format(repo=clean, bin=tmp_path / "bin")
    _set_path(monkeypatch, first, tmp_path)
    assert agents.path_reaches_repo(clean)
    query = agents.query_command(clean, clean / ".lucille" / "floorplan")
    exe = shlex.split(query)[0]
    assert exe != "lu" and os.path.isabs(exe)
    assert os.path.normcase(os.path.dirname(os.path.abspath(exe))) == os.path.normcase(
        str(tmp_path / "bin")
    )
    assert query.endswith(" floorplan query .lucille/floorplan")
    if WINDOWS:  # forward slashes: no quoting, so bash and PowerShell both run it
        assert "\\" not in exe and not query.startswith("'")


def test_a_trailing_separator_is_an_empty_entry_issue_477(
    clean: Path, tmp_path: Path, planted: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _set_path(monkeypatch, None, tmp_path)
    monkeypatch.setenv("PATH", os.environ["PATH"] + os.pathsep)
    assert agents.path_reaches_repo(clean)
    assert not agents.query_command(clean, clean / ".lucille" / "floorplan").startswith(
        "lu "
    )


def test_a_symlinked_entry_into_the_repo_reaches_it_issue_477(
    clean: Path, tmp_path: Path, planted: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    link = tmp_path / "link"
    try:
        link.symlink_to(clean / "tools", target_is_directory=True)
    except OSError:
        pytest.skip("no symlink privilege")
    _set_path(monkeypatch, str(link), tmp_path)
    assert agents.path_reaches_repo(clean)


def test_only_absolute_entries_outside_the_repo_keep_the_bare_name_issue_477(
    clean: Path, tmp_path: Path, planted: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _set_path(monkeypatch, None, tmp_path)
    assert not agents.path_reaches_repo(clean)
    assert agents.query_command(clean, clean / ".lucille" / "floorplan") == (
        "lu floorplan query .lucille/floorplan"
    )


def test_the_allow_rule_and_the_instructions_name_the_same_command_issue_477(
    clean: Path, tmp_path: Path, planted: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from lucille.workspace.floorplan.query import ask_instructions, flow_instructions

    _set_path(monkeypatch, ".", tmp_path)
    agent = agents.make_agent(
        "claude", ["claude"], clean, clean / ".lucille" / "floorplan"
    )
    query = agent.query()
    assert not query.startswith("lu ")
    args = agent.args(agents.Ask("q", "i", {}))
    allowed = args[args.index("--allowedTools") + 1]
    assert allowed == f"Bash({query}:*)"
    graph = {"project": {"name": "SHOP"}}
    assert query in ask_instructions(graph, query)
    assert query in flow_instructions(graph, query)


def _shells() -> list[tuple[str, list[str]]]:
    if not WINDOWS:
        return [("sh", ["/bin/sh", "-c"])]
    root = os.environ.get("SystemRoot", r"C:\Windows")
    powershell = rf"{root}\System32\WindowsPowerShell\v1.0\powershell.exe"
    shells = [("PowerShell", [powershell, "-NoProfile", "-Command"])]
    if GIT_BASH.is_file():  # the shell Claude Code's Bash tool runs on Windows
        shells.append(("Git Bash", [str(GIT_BASH), "-c"]))
    return shells


@pytest.mark.parametrize("entry", [".", "tools", ""], ids=["dot", "relative", "empty"])
def test_a_planted_lucille_never_runs_from_the_agents_shell_issue_477(
    clean: Path,
    tmp_path: Path,
    planted: Path,
    monkeypatch: pytest.MonkeyPatch,
    entry: str,
) -> None:
    """The issue's repro with real files and real shells started in the
    repository: the query command runs ``bin``'s lucille, not a planted one."""
    _set_path(monkeypatch, entry, tmp_path)
    query = agents.query_command(clean, clean / ".lucille" / "floorplan")
    for name, shell in _shells():
        planted.unlink(missing_ok=True)
        subprocess.run([*shell, query], cwd=clean, timeout=120, check=False)
        assert planted.read_text().strip() == "bin", (name, query)
