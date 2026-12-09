"""Switching the served map's Ask engine at run time (``/api/engine``)."""

from __future__ import annotations

import sys
from pathlib import Path
from typing import Any

import pytest

from lucille.workspace.floorplan import agents, serve
from lucille.workspace.floorplan.cli import main

from .test_floorplan_copilot import FAKE_COPILOT

#: A stand-in for the ``claude`` CLI: only its version is asked here.
FAKE_CLAUDE = """\
import sys
if "--version" in sys.argv:
    print("2.0.0 (Claude Code)")
sys.exit(0)
"""


@pytest.fixture
def clis(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> dict[str, str]:
    """Both CLIs, reachable only through the paths given on the command line
    (nothing on the PATH, no ``$FLOORPLAN_*``, no ``~/.local/bin``)."""
    if sys.platform == "win32":
        pytest.skip("the stand-in CLIs are Python scripts run by path")
    empty = tmp_path / "empty"
    empty.mkdir()
    monkeypatch.setenv("PATH", str(empty))
    monkeypatch.setenv("HOME", str(empty))
    monkeypatch.delenv("FLOORPLAN_CLAUDE", raising=False)
    monkeypatch.delenv("FLOORPLAN_COPILOT", raising=False)
    tools = tmp_path / "tools"
    tools.mkdir()
    (tools / "claude.py").write_text(FAKE_CLAUDE)
    (tools / "copilot.py").write_text(FAKE_COPILOT)
    return {"claude": str(tools / "claude.py"), "copilot": str(tools / "copilot.py")}


@pytest.fixture
def state(repo: Path, clis: dict[str, str]) -> serve.MapServer:
    assert main(["build", str(repo), "--no-progress"]) == 0
    command = agents.find_cli("copilot", clis["copilot"])
    return serve.MapServer(
        repo,
        repo / ".lucille" / "floorplan",
        command,
        None,
        "copilot",
        given=dict(clis),
    )


def test_a_given_path_survives_switching(state: serve.MapServer) -> None:
    assert state.settings()["engines"] == {"claude": True, "copilot": True}
    first = state.agent
    claude = state.set_engine("claude")
    assert claude["ok"] and claude["cli"] and claude["engine"] == "claude"
    assert claude["version"] == "2.0.0 (Claude Code)"
    assert '"engine":"claude"' in state.page
    back = state.set_engine("copilot")
    assert back["ok"] and back["cli"] and back["engine"] == "copilot"
    # the agent made at startup is reused: Copilot's wrapper is not rewritten
    assert state.agent is first


def test_an_unknown_engine_is_refused(state: serve.MapServer) -> None:
    result = state.set_engine("codex")
    assert not result["ok"] and result["code"] == "bad_engine"
    assert state.engine == "copilot"


def test_an_unreadable_map_keeps_the_old_engine(state: serve.MapServer) -> None:
    page, agent = state.page, state.agent
    (state.out / "graph.json").write_text("{not json")
    result = state.set_engine("claude")
    assert not result["ok"] and result["code"] == "map_unreadable"
    assert (state.engine, state.agent, state.page) == ("copilot", agent, page)


def test_an_ask_keeps_the_engine_it_started_with(
    state: serve.MapServer, monkeypatch: pytest.MonkeyPatch
) -> None:
    opened = state.open_scan

    def switch_then_open() -> Any:
        # a switch lands after the Ask began, before its CLI starts
        assert state.set_engine("claude")["ok"]
        return opened()

    monkeypatch.setattr(state, "open_scan", switch_then_open)
    sent: list[tuple[str, Any]] = []
    state.ask({"question": "what is ORD1?"}, lambda e, d: sent.append((e, d)) is None)
    assert state.engine == "claude"
    # Copilot answered, read by Copilot's reader (its session is "c1")
    assert sent[-1][0] == "answer"
    assert sent[-1][1]["session"] == "c1"


def test_the_cache_key_names_the_engine_asking(state: serve.MapServer) -> None:
    ask = state._ask({"question": "q"})
    copilot = state.cache_key(ask, "ask")
    claude_agent, _ = state._agent_for("claude")
    claude = state.cache_key(ask, "ask", ("claude", claude_agent))
    assert copilot and claude and copilot != claude


def test_a_missing_cli_never_replaces_a_working_one(
    repo: Path, clis: dict[str, str]
) -> None:
    assert main(["build", str(repo), "--no-progress"]) == 0
    command = agents.find_cli("copilot", clis["copilot"])
    state = serve.MapServer(
        repo, repo / ".lucille" / "floorplan", command, None, "copilot"
    )
    page, agent = state.page, state.agent
    result = state.set_engine("claude")  # no --claude, nothing on the PATH
    assert not result["ok"] and result["code"] == "cli_missing"
    assert (state.engine, state.agent, state.page) == ("copilot", agent, page)
    assert state.settings()["engines"] == {"claude": False, "copilot": True}


def test_the_wrapper_is_replaced_whole_never_through_a_link(
    state: serve.MapServer, tmp_path: Path
) -> None:
    assert isinstance(state.agent, agents.CopilotAgent)
    wrapper = state.agent.wrapper()
    text = wrapper.read_text()
    victim = tmp_path / "victim"
    victim.write_text("keep me")
    wrapper.unlink()
    wrapper.symlink_to(victim)
    state.agent.prepare()
    assert victim.read_text() == "keep me"
    assert not wrapper.is_symlink() and wrapper.read_text() == text
    assert wrapper.stat().st_mode & 0o777 == 0o755
    assert not [p for p in wrapper.parent.iterdir() if p.name.startswith(".")]


def test_each_scan_database_has_its_own_wrapper(repo: Path, tmp_path: Path) -> None:
    out = repo / ".lucille" / "floorplan"
    plain = agents.CopilotAgent(["copilot"], repo, out, None, None)
    one = agents.CopilotAgent(["copilot"], repo, out, None, tmp_path / "a.db")
    two = agents.CopilotAgent(["copilot"], repo, out, None, tmp_path / "b.db")
    assert plain.wrapper().name.startswith(agents.WRAPPER)
    assert len({plain.wrapper(), one.wrapper(), two.wrapper()}) == 3


def test_a_wrapper_that_lost_its_mode_gets_it_back(state: serve.MapServer) -> None:
    assert isinstance(state.agent, agents.CopilotAgent)
    wrapper = state.agent.wrapper()
    wrapper.chmod(0o644)
    state.agent.prepare()
    assert wrapper.stat().st_mode & 0o777 == 0o755


def test_a_repointed_database_link_keeps_the_wrapper_name(
    repo: Path, tmp_path: Path
) -> None:
    (tmp_path / "a.db").write_text("")
    (tmp_path / "b.db").write_text("")
    link = tmp_path / "scan.db"
    try:
        link.symlink_to(tmp_path / "a.db")
    except OSError:
        pytest.skip("no symlink privilege")
    agent = agents.CopilotAgent(
        ["copilot"], repo, repo / ".lucille" / "floorplan", None, link
    )
    before = agent.wrapper()
    link.unlink()
    link.symlink_to(tmp_path / "b.db")
    assert agent.wrapper() == before


def test_a_cli_that_went_away_is_not_offered_again(
    state: serve.MapServer, clis: dict[str, str]
) -> None:
    assert state.set_engine("claude")["ok"]
    assert state.set_engine("copilot")["ok"]
    Path(clis["claude"]).unlink()  # made once, then uninstalled
    assert state.settings()["engines"] == {"claude": False, "copilot": True}
    result = state.set_engine("claude")
    assert not result["ok"] and result["code"] == "cli_missing"
    assert state.engine == "copilot"


def test_a_dotdot_through_a_link_is_not_the_same_wrapper(
    repo: Path, tmp_path: Path
) -> None:
    (tmp_path / "outside" / "child").mkdir(parents=True)
    link = tmp_path / "link"
    try:
        link.symlink_to(tmp_path / "outside" / "child", target_is_directory=True)
    except OSError:
        pytest.skip("no symlink privilege")
    out = repo / ".lucille" / "floorplan"
    via = agents.CopilotAgent(["copilot"], repo, out, None, link / ".." / "scan.db")
    direct = agents.CopilotAgent(["copilot"], repo, out, None, tmp_path / "scan.db")
    assert via.wrapper() != direct.wrapper()


@pytest.mark.parametrize("suffix", ["", "-0123abcd0123abcd", "-0123abcd0123abcd.cmd"])
def test_progress_names_a_search_through_any_wrapper(suffix: str) -> None:
    command = f"/map/.cache/{agents.WRAPPER}{suffix} find ACCT"
    assert agents._query_words(command) == 'Searching the map for "ACCT"'
