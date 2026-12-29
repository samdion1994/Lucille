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


def test_mcp_workspace_refuses_outside_lucille_toml_paths_and_scan_db(
    tmp_path: Path,
) -> None:
    root = tmp_path / "repo"
    root.mkdir()
    outside = tmp_path / "outside"
    outside.mkdir()
    (outside / "SECRET.cpy").write_text(
        "       01 SECRET-KEY PIC X(8) VALUE 'SECRET01'.\n", encoding="utf-8"
    )
    (root / "HELLO.cbl").write_text(
        "       IDENTIFICATION DIVISION.\n"
        "       PROGRAM-ID. HELLO.\n"
        "       PROCEDURE DIVISION.\n"
        "           STOP RUN.\n",
        encoding="utf-8",
    )

    # Outside copybook_path in lucille.toml
    (root / "lucille.toml").write_text(
        f'[cobol.project]\ncopybook_path = ["{outside.as_posix()}"]\n',
        encoding="utf-8",
    )
    with pytest.raises(ToolError, match="outside the workspace root"):
        CobolTools(Workspace(root)).run_command(
            ["cobol", "preprocess", "HELLO.cbl", "--expand"]
        )

    # Outside [scan] db in lucille.toml
    outside_db = outside / "escaped.db"
    (root / "lucille.toml").write_text(
        f'[scan]\ndb = "{outside_db.as_posix()}"\n', encoding="utf-8"
    )
    tools = CobolTools(Workspace(root))
    with pytest.raises(ToolError, match="outside the workspace root"):
        tools.entry_points()
    with pytest.raises(ToolError, match="outside the workspace root"):
        tools.run_write_command(["scan", ".", "--no-progress"])
    assert not outside_db.exists()
