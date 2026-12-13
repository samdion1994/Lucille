"""How the MCP server wires the agent tools: the instructions it sends, the
answer budget and hints over a session, the edit tools, its version, progress
notifications and the ``lu mcp`` help."""

from __future__ import annotations

import asyncio
import json
from pathlib import Path
from typing import Any

import pytest

from lucille import __version__
from lucille.mcp.api import main
from lucille.workspace.agent import ALL_TOOLS, ProjectConfig, Workspace

ENTERPRISE = Path(__file__).resolve().parents[1] / "cobol" / "samples" / "enterprise"


def _workspace() -> Workspace:
    return Workspace(
        ENTERPRISE, ProjectConfig(copybook_path=(str(ENTERPRISE / "copybooks"),))
    )


def test_the_instructions_ask_for_every_form_and_branch() -> None:
    pytest.importorskip("mcp")
    from lucille.mcp.cobol import INSTRUCTIONS

    assert "Search so that nothing is missed" in INSTRUCTIONS
    assert "CALL 'CBLTDLI'" in INSTRUCTIONS
    assert "link_edited_into" in INSTRUCTIONS


def test_hints_and_budget_reach_the_client() -> None:
    pytest.importorskip("mcp")
    from mcp.shared.memory import create_connected_server_and_client_session

    from lucille.mcp.cobol import build_server

    server = build_server(_workspace(), "all", max_answer_bytes=3000)

    async def run() -> list[Any]:
        async with create_connected_server_and_client_session(
            server._mcp_server
        ) as client:
            return [
                await client.call_tool("codebase_overview", {}),
                await client.call_tool("program_brief", {"file": "BATCHSEQ.cbl"}),
            ]

    overview, brief = asyncio.run(run())
    content = overview.structuredContent
    assert len(json.dumps(content, separators=(",", ":"))) <= 3000
    assert any(t.get("reason") == "answer budget" for t in content["truncated"])
    assert brief.structuredContent["next"]


def test_edit_tools_are_listed_and_answer_over_a_session() -> None:
    pytest.importorskip("mcp")
    from mcp.shared.memory import create_connected_server_and_client_session

    from lucille.mcp.cobol import build_server, select_tools

    workspace = _workspace()
    assert {"check_changes", "unused_code", "ask"} <= select_tools("auto", workspace)
    server = build_server(workspace, "edit")

    async def run() -> tuple[list[Any], Any, Any]:
        async with create_connected_server_and_client_session(
            server._mcp_server
        ) as client:
            listed = (await client.list_tools()).tools
            unused = await client.call_tool("unused_code", {"limit": 1})
            asked = await client.call_tool(
                "ask", {"question": "what does widening CUST-ID touch"}
            )
            return listed, unused, asked

    listed, unused, asked = asyncio.run(run())
    assert {t.name for t in listed} == {"check_changes", "unused_code", "ask"}
    assert all(t.annotations.readOnlyHint for t in listed)
    assert unused.structuredContent["answer"]["summary"]["programs"] > 1
    assert asked.structuredContent["answer"]["ran"]
    assert "check_changes" in (server.instructions or "")


def test_server_version_is_the_package_version() -> None:
    pytest.importorskip("mcp")
    from lucille.mcp.cobol import build_server

    server = build_server(Workspace(ENTERPRISE), "all")
    options = server._mcp_server.create_initialization_options()
    assert options.server_version == __version__


def test_mcp_help_lists_every_tool_and_the_config_flags(
    capsys: pytest.CaptureFixture[str],
) -> None:
    assert main(["--help"]) == 0
    out = " ".join(capsys.readouterr().out.split())
    assert out.startswith("usage: lu mcp")
    for tool in ALL_TOOLS:
        assert tool in out, tool
    assert "--config" in out and "--no-config" in out


@pytest.mark.parametrize(
    "argv",
    [
        ["--tools", "none", "--config", "missing-lucille.toml"],
        ["--tools", "none", "--config", "x.toml", "--no-config"],
    ],
)
def test_tools_none_still_checks_the_config_flags(
    argv: list[str], tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    pytest.importorskip("mcp")
    assert main(["--root", str(tmp_path), *argv]) == 2
    assert capsys.readouterr().err.startswith("error:")


@pytest.mark.parametrize("flag", ["--conf", "--no-c"])
def test_config_flags_are_not_abbreviated(
    flag: str, capsys: pytest.CaptureFixture[str]
) -> None:
    args = [flag, "x.toml"] if flag == "--conf" else [flag]
    assert main(args) == 2
    assert "unrecognized arguments" in capsys.readouterr().err


def test_module_entry_point_prepares_the_process(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    import lucille.mock.api

    calls: list[str] = []
    monkeypatch.setattr(lucille.mock.api, "prepare_process", lambda: calls.append("x"))
    monkeypatch.setattr("lucille.mcp.api._serve", lambda args: None)
    assert main(["--root", str(tmp_path)], prepare_process=True) == 0
    assert main(["--root", str(tmp_path), "--no-mock"], prepare_process=True) == 0
    assert main(["--root", str(tmp_path)]) == 0
    assert calls == ["x"]


def test_progress_is_reported_while_facts_are_read() -> None:
    pytest.importorskip("mcp")
    from mcp.shared.memory import create_connected_server_and_client_session

    from lucille.mcp.cobol import build_server

    server = build_server(_workspace(), "all")
    seen: list[tuple[float, float | None, str | None]] = []

    async def on_progress(
        progress: float, total: float | None, message: str | None
    ) -> None:
        seen.append((progress, total, message))

    async def run() -> None:
        async with create_connected_server_and_client_session(
            server._mcp_server
        ) as client:
            await client.call_tool(
                "codebase_overview", {}, progress_callback=on_progress
            )

    asyncio.run(run())
    assert seen
    assert any("reading" in (message or "") for _, _, message in seen)


def test_run_commands_over_a_session() -> None:
    pytest.importorskip("mcp")
    from mcp.shared.memory import create_connected_server_and_client_session

    from lucille.mcp.cobol import build_server

    server = build_server(_workspace(), "cli")

    async def run() -> tuple[list[Any], Any, Any, Any]:
        async with create_connected_server_and_client_session(
            server._mcp_server
        ) as client:
            listed = (await client.list_tools()).tools
            listing = await client.call_tool("run_command", {})
            ran = await client.call_tool(
                "run_command", {"args": ["jcl", "parse", "--help"]}
            )
            refused = await client.call_tool("run_command", {"args": ["scan", "."]})
            return listed, listing, ran, refused

    listed, listing, ran, refused = asyncio.run(run())
    hints = {t.name: t.annotations for t in listed}
    assert set(hints) == {"run_command", "run_write_command"}
    assert hints["run_command"].readOnlyHint is True
    assert hints["run_write_command"].readOnlyHint is False
    assert hints["run_write_command"].destructiveHint is True
    answer = listing.structuredContent["answer"]
    assert "jcl lint" in answer["commands"] and "scan" in answer["write_commands"]
    assert ran.structuredContent["answer"]["exit_code"] == 0
    assert refused.isError and "run_write_command" in refused.content[0].text
    assert "run_write_command" in (server.instructions or "")


def test_a_command_runs_while_another_call_holds_the_lock() -> None:
    """A child-process tool takes no workspace lock, so a long command
    (a scan, a test run) leaves the server answering."""
    pytest.importorskip("mcp")
    from mcp.shared.memory import create_connected_server_and_client_session

    from lucille.mcp.cobol import build_server

    workspace = _workspace()
    server = build_server(workspace, "cli,read_source")

    async def run() -> Any:
        async with create_connected_server_and_client_session(
            server._mcp_server
        ) as client:
            return await client.call_tool("run_command", {"args": ["jcl", "--help"]})

    assert workspace.lock.acquire(timeout=10)
    try:
        ran = asyncio.run(asyncio.wait_for(run(), timeout=60))
    finally:
        workspace.lock.release()
    assert ran.structuredContent["answer"]["exit_code"] == 0


def test_auto_inside_a_list_adds_the_default_set() -> None:
    pytest.importorskip("mcp")
    from lucille.mcp.cobol import select_tools

    workspace = _workspace()
    auto = select_tools("auto", workspace)
    combined = select_tools("auto,data", workspace)
    assert auto < combined
    assert select_tools("data", workspace) <= combined
