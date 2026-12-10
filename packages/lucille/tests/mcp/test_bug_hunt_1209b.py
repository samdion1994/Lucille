"""The MCP server's read-only tools and root check (second 2026-12-09 bug
hunt, MCP findings 5 and 8)."""

from __future__ import annotations

from pathlib import Path

import pytest


def test_the_server_marks_its_read_only_tools() -> None:
    pytest.importorskip("mcp")
    from lucille.mcp import cobol

    assert "change_scope" in cobol._READ_ONLY_TOOLS
    assert "metrics" not in cobol._READ_ONLY_TOOLS
    assert "run_write_command" not in cobol._READ_ONLY_TOOLS


def test_the_server_refuses_the_disk_root_and_the_home_folder() -> None:
    from lucille.mcp import api

    for root in ("/", str(Path.home())):
        with pytest.raises(api._UsageError, match="start the server in the checkout"):
            api._check_root(root)
