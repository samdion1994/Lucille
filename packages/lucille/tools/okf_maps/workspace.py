"""OKF staleness map for lucille.workspace: source prefix -> the .okf pages that
cover it."""

from __future__ import annotations

# The first matching prefix wins; the change is covered when its page changes
# with it.
MATCH = "first"
OKF_LOG = None  # log.md is an archive: it never stands in for a page

OKF_MAP: list[tuple[str, list[str]]] = [
    # The agent tools the MCP server serves: still documented on the server's
    # page, .okf/cobol/mcp.md, which tools/okf_check.py verifies.
    ("src/lucille/workspace/agent/", [".okf/cobol/mcp.md"]),
    ("tests/workspace/agent/", [".okf/cobol/mcp.md"]),
    (
        "src/lucille/workspace/cli/",
        [".okf/workspace/cli.md", ".okf/workspace/index.md"],
    ),
    ("tests/workspace/cli/", [".okf/workspace/cli.md", ".okf/workspace/index.md"]),
    (
        "src/lucille/workspace/floorplan/",
        [".okf/workspace/floorplan.md", ".okf/workspace/index.md"],
    ),
    (
        "tests/workspace/floorplan/",
        [".okf/workspace/floorplan.md", ".okf/workspace/index.md"],
    ),
    (
        "src/lucille/workspace/docs/",
        [".okf/workspace/docs-testdata-bench.md", ".okf/workspace/index.md"],
    ),
    (
        "tests/workspace/docs/",
        [".okf/workspace/docs-testdata-bench.md", ".okf/workspace/index.md"],
    ),
    (
        "src/lucille/workspace/testdata/",
        [".okf/workspace/docs-testdata-bench.md", ".okf/workspace/index.md"],
    ),
    (
        "tests/workspace/testdata/",
        [".okf/workspace/docs-testdata-bench.md", ".okf/workspace/index.md"],
    ),
    (
        "src/lucille/workspace/bench/",
        [".okf/workspace/docs-testdata-bench.md", ".okf/workspace/index.md"],
    ),
    (
        "tests/workspace/bench/",
        [".okf/workspace/docs-testdata-bench.md", ".okf/workspace/index.md"],
    ),
    ("src/lucille/workspace/", [".okf/workspace/index.md"]),
    ("tests/workspace/", [".okf/workspace/index.md"]),
]
