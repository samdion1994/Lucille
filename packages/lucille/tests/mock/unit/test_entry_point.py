"""`lucille.mock.api.main` / `command_help`, and when the old state directory
(`~/.mockymock`, `~/.lucille/mock`) moves into the per-user layout (#66): only once a command line parsed and its command needs the
state directory, never on `--help` or a usage error."""

from __future__ import annotations

import os
import subprocess
import sys
from pathlib import Path

import pytest

import lucille.mock.api as api
from lucille.mock import _state
from lucille.mock.cli.parser import _GROUPED_COMMANDS


@pytest.fixture
def home(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    """A home holding only the pre-rename state directory."""
    monkeypatch.setenv("HOME", str(tmp_path))
    monkeypatch.setenv("USERPROFILE", str(tmp_path))
    monkeypatch.setattr(Path, "home", classmethod(lambda cls: tmp_path))
    monkeypatch.setenv("LUCILLE_STATE_DIR", str(tmp_path / "state"))
    monkeypatch.setattr(_state, "_migration_armed", False)
    monkeypatch.setattr(
        "lucille.mock.runtime._proc.install_termination_handler", lambda: None
    )
    legacy = tmp_path / ".mockymock" / "work"
    legacy.mkdir(parents=True)
    (legacy / "cache.txt").write_text("kept", encoding="utf-8")
    return tmp_path


def _moved(home: Path) -> bool:
    return (home / "state" / "toolchains" / "work" / "cache.txt").is_file()


def test_command_help_lists_every_command_with_its_help():
    helps = api.command_help()
    assert set(helps) | set(api.more_commands()) <= set(_GROUPED_COMMANDS)
    assert helps["run"]
    assert all(isinstance(text, str) and text for text in helps.values())


def test_command_help_names_every_verb_lucille_mock_help_lists(
    capsys: pytest.CaptureFixture[str],
):
    from lucille.cli import main

    assert main(["mock", "--help"]) == 0
    table = capsys.readouterr().out.split("More:")[0]
    described = {
        line.split()[0] for line in table.splitlines() if line.startswith("  ")
    }
    # The rest are named on the "More:" line; the tool commands and the
    # retired doctor and collect still run but are not listed.
    assert described == set(api.command_help())


@pytest.mark.parametrize(
    ("argv", "code"),
    [
        (["--help"], 0),
        (["--version"], 0),
        (["run", "--help"], 0),
        ([], 2),
        (["rnu"], 2),
        (["run", "--no-such-flag"], 2),
    ],
)
def test_help_and_usage_errors_return_a_code_and_move_nothing(
    home: Path, argv: list[str], code: int, capsys: pytest.CaptureFixture[str]
):
    assert api.main(argv) == code
    assert not _state._migration_armed
    assert (home / ".mockymock").is_dir()
    assert not _moved(home)


def test_prog_names_the_command_in_usage_lines(
    home: Path, capsys: pytest.CaptureFixture[str]
):
    assert api.main(["rnu"], prog="mocky") == 2
    err = capsys.readouterr().err
    assert "mocky: unknown command 'rnu' (did you mean 'run'?)" in err
    assert api.main(["--help"], prog="mocky") == 0
    assert capsys.readouterr().out.startswith("usage: mocky <command>")


def test_a_command_that_never_touches_the_state_directory_moves_nothing(
    home: Path, capsys: pytest.CaptureFixture[str]
):
    assert api.main(["explain", "--list"]) == 0
    assert not _moved(home)


def test_the_first_use_of_the_state_directory_moves_it_once(
    home: Path, capsys: pytest.CaptureFixture[str]
):
    assert api.main(["skills", "plugin"]) == 0
    assert _moved(home)
    assert not (home / ".mockymock").exists()
    assert (home / "state" / "plugins" / "claude-plugin").is_dir()
    assert "lu mock: moved" in capsys.readouterr().err


def test_the_newer_lucille_mock_directory_moves_part_by_part(
    home: Path, capsys: pytest.CaptureFixture[str]
):
    # #66: ~/.lucille/mock (newer than ~/.mockymock) wins; each part goes to
    # its area, an existing part stays, and the emptied folders go.
    old = home / ".lucille" / "mock"
    (old / "gnucobol" / "3.2").mkdir(parents=True)
    (old / "claude-plugin").mkdir()
    (home / "state" / "plugins" / "claude-plugin").mkdir(parents=True)
    moved = _state.migrate_state_dir()
    assert [new.relative_to(home).as_posix() for _, new in moved] == [
        "state/toolchains/gnucobol"
    ]
    assert (home / "state" / "toolchains" / "gnucobol" / "3.2").is_dir()
    assert (old / "claude-plugin").is_dir()  # its new place was taken
    assert (home / ".mockymock" / "work").is_dir()  # the older one is left


def test_a_gnucobol_home_set_into_the_old_folder_keeps_it_there(
    home: Path, monkeypatch: pytest.MonkeyPatch
):
    # Review of #66: the old docs said to point LUCILLE_MOCK_GNUCOBOL_HOME
    # into ~/.lucille/mock/gnucobol; moving it would strand that setting.
    tree = home / ".lucille" / "mock" / "gnucobol" / "3.2" / "gnucobol"
    tree.mkdir(parents=True)
    monkeypatch.setenv("LUCILLE_MOCK_GNUCOBOL_HOME", str(tree))
    assert _state.migrate_state_dir() == []
    assert tree.is_dir()


def test_an_emptied_legacy_directory_is_removed(home: Path):
    _state.migrate_state_dir()
    assert _moved(home)
    assert not (home / ".mockymock").exists()


def test_the_toolchain_choice_moves_the_state_directory(home: Path):
    from lucille.mock.runtime import toolchain

    api.prepare_process()
    assert not _moved(home)
    toolchain.selected()
    assert _moved(home)


def test_a_library_caller_never_moves_it(home: Path):
    from lucille.mock.runtime import toolchain

    toolchain.selected()
    assert not _moved(home)


def test_main_turns_a_handlers_system_exit_into_a_code(
    home: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
):
    def exits(_args: object) -> int:
        raise SystemExit("gave up")

    monkeypatch.setattr("lucille.mock.cli.main._dispatch", exits)
    assert api.main(["explain", "--list"]) == 1
    assert "gave up" in capsys.readouterr().err


def _run(code: str, home: Path) -> subprocess.CompletedProcess[str]:
    env = {
        **os.environ,
        "HOME": str(home),
        "USERPROFILE": str(home),
        "LUCILLE_STATE_DIR": str(home / "state"),
    }
    return subprocess.run(
        [sys.executable, "-c", code],
        capture_output=True,
        text=True,
        env=env,
        timeout=120,
        check=False,
    )


@pytest.mark.parametrize(
    "words",
    [["mock", "--help"], ["mock", "run", "--help"], ["mock", "run", "--bogus"]],
)
def test_the_lucille_command_moves_nothing_on_help_or_a_usage_error(
    tmp_path: Path, words: list[str]
):
    legacy = tmp_path / ".mockymock"
    legacy.mkdir()
    result = _run(
        f"import sys; sys.argv = ['lucille', *{words!r}]\n"
        "from lucille.cli import run\nrun()",
        tmp_path,
    )
    assert result.returncode in (0, 2), result.stderr
    assert legacy.is_dir()
    assert not (tmp_path / ".lucille").exists()
    assert not (tmp_path / "state").exists()


@pytest.mark.parametrize(
    "code",
    [
        "import sys; sys.argv = ['lucille', 'mock', 'skills', 'plugin']\n"
        "from lucille.cli import run\nrun()",
        "import sys; sys.argv = ['python -m lucille.mock', 'skills', 'plugin']\n"
        "from lucille.mock.cli.main import main\nsys.exit(main())",
        "import sys\nfrom lucille.mock.api import main\n"
        "sys.exit(main(['skills', 'plugin']))",
    ],
    ids=["lucille", "python-m", "api"],
)
def test_every_entry_point_moves_it_for_a_command_that_needs_it(
    tmp_path: Path, code: str
):
    (tmp_path / ".mockymock" / "work").mkdir(parents=True)
    result = _run(code, tmp_path)
    assert result.returncode == 0, result.stderr
    assert (tmp_path / "state" / "toolchains" / "work").is_dir()
    assert not (tmp_path / ".mockymock").exists()
