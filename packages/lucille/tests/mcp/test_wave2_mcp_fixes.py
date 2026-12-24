"""MCP server tests for Wave 2 fixes: read-only ``run_command`` allows ``lu defs``."""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from lucille.workspace.agent import CobolTools, ToolError, Workspace


def test_mcp_run_command_allows_readonly_defs_and_blocks_write_flags(
    tmp_path: Path,
) -> None:
    (tmp_path / "sample.csd").write_text(
        "DEFINE PROGRAM(P1) GROUP(G1)\n", encoding="utf-8"
    )
    tools = CobolTools(Workspace(tmp_path))
    res = tools.run_command(["defs", "sample.csd"])
    assert "error" not in res
    assert res["answer"]["exit_code"] == 0
    parsed = res["answer"].get("json") or json.loads(res["answer"].get("stdout", "{}"))
    assert parsed["kind"] == "CSD"

    with pytest.raises(ToolError, match="run_write_command"):
        tools.run_command(["defs", "sample.csd", "-o", "out.json"])
    assert not (tmp_path / "out.json").exists()
