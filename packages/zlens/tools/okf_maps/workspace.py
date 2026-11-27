"""OKF staleness map for zlens.workspace: source prefix -> the .okf pages that
cover it."""

from __future__ import annotations

# The first matching prefix wins; the change is covered when its page changes
# with it.
MATCH = "first"
OKF_LOG = None  # log.md is an archive: it never stands in for a page

OKF_MAP: list[tuple[str, list[str]]] = [
    # The agent tools the MCP server serves: still documented on the server's
    # page, .okf/cobol/mcp.md, which tools/okf_check.py verifies.
    ("src/zlens/workspace/agent/", [".okf/cobol/mcp.md"]),
    ("tests/workspace/agent/", [".okf/cobol/mcp.md"]),
    ("src/zlens/workspace/", [".okf/workspace/index.md"]),
    ("tests/workspace/", [".okf/workspace/index.md"]),
]
