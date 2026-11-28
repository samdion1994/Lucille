"""``lu init`` and the Claude Code hooks it writes (``.claude/settings.json``)."""

from __future__ import annotations

import json
import os
import shutil
import subprocess
from pathlib import Path

import pytest

from lucille.cli import main as lucille_main
from lucille.workspace.cli import init_hooks

REPO = Path(__file__).resolve().parents[5]
PROGRAM = (
    "       IDENTIFICATION DIVISION.\n"
    "       PROGRAM-ID. STAGE1.\n"
    "       PROCEDURE DIVISION.\n"
    "           GOBACK.\n"
)
RUNS = [hook.run for hook in init_hooks.HOOKS]


@pytest.fixture
def shop(tmp_path: Path) -> Path:
    (tmp_path / "src").mkdir()
    (tmp_path / "src" / "STAGE1.cbl").write_text(PROGRAM)
    return tmp_path


def _init(shop: Path, *argv: str) -> int:
    return int(lucille_main(["init", "--root", str(shop), *argv]) or 0)


def _commands(settings: Path, event: str) -> list[str]:
    groups = json.loads(settings.read_text())["hooks"][event]
    return [h["command"] for group in groups for h in group["hooks"]]


def test_init_writes_the_four_hooks(
    shop: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    assert _init(shop) == 0
    assert "settings.json" in capsys.readouterr().out
    settings = shop / ".claude" / "settings.json"
    prompt = _commands(settings, "UserPromptSubmit")
    edit = _commands(settings, "PostToolUse")
    assert [c.rsplit("|| ", 1)[1] for c in prompt + edit] == RUNS
    # Silent where lu is not installed, and each has its off switch.
    for command, hook in zip(prompt + edit, init_hooks.HOOKS, strict=True):
        assert "! command -v lu >/dev/null 2>&1 ||" in command
        assert command.startswith(f'[ "${{{hook.switch}:-on}}" = off ]')
    groups = json.loads(settings.read_text())["hooks"]["PostToolUse"]
    assert [g["matcher"] for g in groups] == [
        "Edit|Write|MultiEdit",
        "Edit|Write|MultiEdit|Bash",
    ]
    assert (
        "matcher"
        not in json.loads(settings.read_text())["hooks"]["UserPromptSubmit"][0]
    )


def test_init_twice_adds_nothing(
    shop: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    _init(shop)
    settings = shop / ".claude" / "settings.json"
    first = settings.read_bytes()
    capsys.readouterr()
    assert _init(shop) == 0
    assert "up to date" in capsys.readouterr().out
    assert settings.read_bytes() == first


def test_init_keeps_what_the_settings_file_holds(shop: Path) -> None:
    settings = shop / ".claude" / "settings.json"
    settings.parent.mkdir()
    own = {"type": "command", "command": "lu ask --hook --max-lines 20"}
    settings.write_text(
        json.dumps(
            {
                "permissions": {"allow": ["Bash(lu:*)"]},
                "hooks": {
                    "UserPromptSubmit": [{"hooks": [own]}],
                    "Stop": [{"hooks": [{"type": "command", "command": "true"}]}],
                },
            }
        )
    )
    assert _init(shop) == 0
    data = json.loads(settings.read_text())
    assert data["permissions"] == {"allow": ["Bash(lu:*)"]}
    assert data["hooks"]["Stop"][0]["hooks"][0]["command"] == "true"
    # The user's own `lu ask --hook` stays the only one; the rest are added.
    prompt = _commands(settings, "UserPromptSubmit")
    assert prompt[0] == own["command"]
    assert sum("lu ask --hook" in c for c in prompt) == 1
    assert sum("lu mock app diff --hook" in c for c in prompt) == 1
    assert len(_commands(settings, "PostToolUse")) == 2


def test_no_hooks_and_dry_run_write_no_settings(
    shop: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    assert _init(shop, "--no-hooks") == 0
    assert not (shop / ".claude").exists()
    capsys.readouterr()
    assert _init(shop, "--dry-run") == 0
    out = capsys.readouterr().out
    assert "would write" in out and "lu ask --hook" in out
    assert not (shop / ".claude").exists()


@pytest.mark.parametrize(
    ("text", "why"),
    [
        ("{not json", "not valid JSON"),
        ("[]", "not a JSON object"),
        ('{"hooks": []}', '"hooks" is not an object'),
        ('{"hooks": {"PostToolUse": {}}}', '"hooks.PostToolUse" is not a list'),
    ],
)
def test_a_settings_file_init_cannot_read_stops_it_before_any_write(
    shop: Path, capsys: pytest.CaptureFixture[str], text: str, why: str
) -> None:
    settings = shop / ".claude" / "settings.json"
    settings.parent.mkdir()
    settings.write_text(text)
    assert _init(shop) == 1
    err = capsys.readouterr().err
    assert why in err and "--no-hooks" in err
    assert settings.read_text() == text
    assert not (shop / "AGENTS.md").exists()


def test_merge_tolerates_odd_groups() -> None:
    odd = json.dumps({"hooks": {"UserPromptSubmit": ["x", {"hooks": "y"}, {}]}})
    merged = json.loads(init_hooks.merge_settings(odd))
    assert merged["hooks"]["UserPromptSubmit"][:3] == ["x", {"hooks": "y"}, {}]
    assert len(merged["hooks"]["UserPromptSubmit"]) == 5


# -- the plugins' hooks stand down where init's hooks are -----------------------


def test_testing_plugin_hooks_stand_down_for_inits() -> None:
    """The cobol-testing plugin runs the same two lu mock hooks: each looks
    for init's in the checkout's settings first, so neither runs twice."""
    path = REPO / "ai/plugins/cobol-testing/hooks/hooks.json"
    text = json.dumps(json.loads(path.read_text())["hooks"])
    for hook in init_hooks.HOOKS:
        if hook.run.startswith("lu mock"):
            guard = (
                f"grep -qs '{hook.run}' "
                '\\"${CLAUDE_PROJECT_DIR:-.}/.claude/settings.json\\" || '
                f"{hook.run}"
            )
            assert guard in text


@pytest.mark.skipif(shutil.which("sh") is None, reason="needs a POSIX shell")
@pytest.mark.parametrize(
    ("script", "installed", "ran"),
    [
        ("ask-prompt.sh", True, False),
        ("ask-prompt.sh", False, True),
        ("check-edit.sh", True, False),
        ("check-edit.sh", False, True),
    ],
)
def test_cobol_plugin_hooks_stand_down_for_inits(
    shop: Path, tmp_path: Path, script: str, installed: bool, ran: bool
) -> None:
    if installed:
        _init(shop)
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    marker = tmp_path / "ran"
    lu = bin_dir / "lu"
    lu.write_text(f'#!/bin/sh\ncat >/dev/null\necho ran > "{marker}"\n')
    lu.chmod(0o755)
    for tool in ("sh", "cat", "grep", "dirname", "mktemp", "rm", "head"):
        found = shutil.which(tool)
        assert found
        os.symlink(found, bin_dir / tool)
    event = {"tool_input": {"file_path": str(shop / "src" / "STAGE1.cbl")}}
    subprocess.run(
        ["sh", str(REPO / "ai/plugins/cobol/hooks" / script)],
        input=json.dumps(event),
        text=True,
        check=False,
        env={
            "PATH": str(bin_dir),
            "CLAUDE_PROJECT_DIR": str(shop),
            # A root without the lucille source: the script takes lu from PATH.
            "CLAUDE_PLUGIN_ROOT": str(tmp_path),
        },
    )
    assert marker.exists() is ran


# -- init reads the programs ahead of time ------------------------------------


def test_init_reads_the_programs_ahead_of_time(
    shop: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    assert _init(shop) == 0
    out = capsys.readouterr().out
    assert "read 1 program(s) in" in out
    assert "--no-warm skips this" in out


def test_no_warm_and_dry_run_read_nothing(
    shop: Path,
    capsys: pytest.CaptureFixture[str],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from lucille.workspace.cli import ask

    def never(*_args: object, **_kwargs: object) -> tuple[int, str]:
        raise AssertionError("init ran a command")

    monkeypatch.setattr(ask, "run_command", never)
    assert _init(shop, "--no-warm") == 0
    assert _init(shop, "--dry-run") == 0
    assert "program(s)" not in capsys.readouterr().out


def test_a_warm_up_that_fails_does_not_fail_init(
    shop: Path,
    capsys: pytest.CaptureFixture[str],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from lucille.workspace.cli import ask

    monkeypatch.setattr(ask, "run_command", lambda *_a, **_k: (1, "boom"))
    assert _init(shop) == 0
    assert "could not read the 1 program(s) ahead of time" in capsys.readouterr().out


def test_the_block_names_the_short_answers(shop: Path) -> None:
    _init(shop, "--no-warm")
    block = (shop / "AGENTS.md").read_text()
    assert "data-items PROG.cbl --record RECORD-NAME" in block
    assert "lu call-tree NAME" in block
