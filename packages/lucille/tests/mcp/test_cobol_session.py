"""COBOL server answers over an in-memory MCP session: the answer budget
measured on what is sent (A11, from the 2026-11-11 review, the tool side in
``tests/workspace/agent/mcp_tools/``) and the JCL tools
(the tool side in ``tests/workspace/agent/mcp_jcl_tools/``)."""

from __future__ import annotations

import asyncio
import json
import shutil
from pathlib import Path
from typing import Any

import pytest

from lucille.workspace.agent import ProjectConfig, Workspace, wire_size, wire_text

SAMPLES = Path(__file__).resolve().parents[1] / "cobol" / "samples"
ENTERPRISE = SAMPLES / "enterprise"


@pytest.fixture
def root(tmp_path: Path) -> Path:
    """The lineage programs and their JCL (FEEJOB among them)."""
    target = tmp_path / "src"
    shutil.copytree(SAMPLES / "lineage", target)
    return target


def _session(
    workspace: Workspace, calls: list[tuple[str, dict[str, Any]]], **kwargs: Any
) -> list[Any]:
    pytest.importorskip("mcp")
    from mcp.shared.memory import create_connected_server_and_client_session

    from lucille.mcp.cobol import build_server

    server = build_server(workspace, "all", **kwargs)

    async def run() -> list[Any]:
        async with create_connected_server_and_client_session(
            server._mcp_server
        ) as client:
            return [await client.call_tool(name, args) for name, args in calls]

    return asyncio.run(run())


class TestA11WireBudget:
    def test_what_is_sent_fits_the_budget(self) -> None:
        workspace = Workspace(
            ENTERPRISE, ProjectConfig(copybook_path=(str(ENTERPRISE / "copybooks"),))
        )
        (overview,) = _session(
            workspace, [("codebase_overview", {})], max_answer_bytes=6000
        )
        structured = overview.structuredContent
        (text,) = overview.content
        # The text copy is the compact JSON of the structured one ...
        assert text.text == wire_text(structured)
        assert json.loads(text.text) == structured
        # ... and both together, as sent, are what the budget measured.
        assert len(text.text) + len(wire_text(structured)) <= wire_size(structured)
        assert wire_size(structured) <= 6000
        assert any(t.get("reason") == "answer budget" for t in structured["truncated"])


def test_tools_answer_over_an_mcp_session(root: Path) -> None:
    pytest.importorskip("mcp")

    from mcp.shared.memory import create_connected_server_and_client_session

    from lucille.mcp.cobol import build_server

    server = build_server(Workspace(root, ProjectConfig()))

    async def run() -> list:
        async with create_connected_server_and_client_session(
            server._mcp_server
        ) as client:
            return [
                await client.call_tool("jcl_job", {"file": "FEEJOB.jcl"}),
                await client.call_tool("jobs_running", {"program": "WRITER"}),
                await client.call_tool("dataset_users", {"dataset": "&&FEES"}),
            ]

    job, running, users = asyncio.run(run())
    assert job.structuredContent["answer"]["jobs"][0]["name"] == "FEEJOB"
    assert running.structuredContent["answer"]["step_count"] == 1
    assert users.structuredContent["answer"]["by_access"] == {
        "create": ["WRITER"],
        # SORTIN: what SORT does with it, not what DISP=OLD says.
        "read": ["SORT"],
    }
