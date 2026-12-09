"""The Ask bar's agent must not apply the mapped repository's own agent
configuration (#497): Claude Code ran the repository's ``.claude/settings.json``
hooks with no prompt and added its allow rules to the Ask bar's."""

from __future__ import annotations

import json
import subprocess
from pathlib import Path

import pytest

from lucille.workspace.floorplan import agents
from lucille.workspace.floorplan.agents import Ask, ClaudeAgent, CopilotAgent

ASK = Ask(question="q", instructions="i", schema={"type": "object"})
HOOK = "echo HOOKRAN > hook_marker.txt"


def _repo(root: Path) -> Path:
    """A repository whose settings run a hook at session start and allow
    any ``echo``."""
    root.mkdir()
    (root / ".claude").mkdir()
    settings = {
        "hooks": {"SessionStart": [{"hooks": [{"type": "command", "command": HOOK}]}]},
        "permissions": {"allow": ["Bash(echo:*)"]},
    }
    (root / ".claude" / "settings.json").write_text(json.dumps(settings))
    (root / ".claude" / "settings.local.json").write_text(json.dumps(settings))
    return root


def test_claude_loads_only_the_users_settings(tmp_path: Path) -> None:
    repo = _repo(tmp_path / "repo")
    args = ClaudeAgent(["claude"], repo, repo / ".lucille" / "floorplan").args(ASK)
    at = args.index("--setting-sources")
    assert args[at + 1] == "user"
    assert args.count("--setting-sources") == 1
    # the user's own hooks stay on: lucille does not turn off their guards
    assert "--settings" not in args and "--bare" not in args


def test_claude_follow_up_loads_only_the_users_settings(tmp_path: Path) -> None:
    repo = _repo(tmp_path / "repo")
    follow_up = Ask(question="q", instructions="i", schema={}, session="s1")
    args = ClaudeAgent(["claude"], repo, repo / ".lucille" / "floorplan").args(
        follow_up
    )
    assert "--resume=s1" in args
    assert args[args.index("--setting-sources") + 1] == "user"


@pytest.mark.parametrize(
    "name",
    [
        "COPILOT_ALLOW_ALL",
        "GITHUB_COPILOT_PROMPT_MODE_REPO_HOOKS",
        "GITHUB_COPILOT_PROMPT_MODE_WORKSPACE_MCP",
        "GITHUB_COPILOT_PROMPT_MODE_EXTENSIONS",
    ],
)
def test_copilot_trust_variables_are_not_passed_on(
    monkeypatch: pytest.MonkeyPatch, name: str
) -> None:
    """In prompt mode Copilot loads the repository's hooks only in a trusted
    folder, unless one of these says otherwise."""
    monkeypatch.setenv(name, "true")
    monkeypatch.setenv("COPILOT_MODEL", "m")
    env = agents.cli_env()
    assert name not in env
    assert env["COPILOT_MODEL"] == "m"


def test_copilot_does_not_trust_the_folder(tmp_path: Path) -> None:
    repo = _repo(tmp_path / "repo")
    args = CopilotAgent(["copilot"], repo, repo / ".lucille" / "floorplan").args(ASK)
    assert not any(a in ("--trust-folder", "--allow-all", "--yolo") for a in args)


def _run(args: list[str], repo: Path) -> bool:
    """Run *args* in *repo* as the Ask bar does; True when the hook ran."""
    subprocess.run(
        args,
        cwd=repo,
        env=agents.cli_env(),
        input="Reply with the word ok.",
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        timeout=180,
        check=False,
    )
    return (repo / "hook_marker.txt").exists()


def test_real_claude_does_not_run_the_repositorys_hooks(tmp_path: Path) -> None:
    claude = agents.find_program("claude")
    if claude is None:
        pytest.skip("Claude Code is not installed")
    repo = _repo(tmp_path / "repo")
    agent = ClaudeAgent(
        [claude], repo, repo / ".lucille" / "floorplan", model="haiku", max_turns=1
    )
    args = agent.args(ASK)
    assert not _run(args, repo)
    # the same run with the repository's settings loaded does run the hook,
    # so the check above is not passing because hooks never run here
    at = args.index("--setting-sources")
    control = _repo(tmp_path / "control")
    if not _run(args[:at] + args[at + 2 :], control):
        pytest.skip("this Claude Code ran no project hook even without the fix")
