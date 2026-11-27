"""OKF staleness map for lucille.mock: source prefix -> the .okf pages that cover it."""

from __future__ import annotations

# First matching prefix wins, so specific paths come before their directory.
# A change is covered when ANY of the matched pages changes with it: mapped
# per package, so the friction stays low (#70).
MATCH = "first"
OKF_LOG = None  # log.md is an archive: it never stands in for a page

OKF_MAP: list[tuple[str, list[str]]] = [
    ("src/lucille/mock/dsl/", [".okf/mock/dsl.md"]),
    ("src/lucille/mock/analysis/", [".okf/mock/analysis.md"]),
    ("src/lucille/mock/splicer/", [".okf/mock/splicer.md"]),
    ("src/lucille/mock/runtime/", [".okf/mock/runtime.md"]),
    ("src/lucille/mock/runner/", [".okf/mock/runtime.md"]),
    ("src/lucille/mock/report/", [".okf/mock/report.md"]),
    ("src/lucille/mock/web/", [".okf/mock/dashboard.md"]),
    ("src/lucille/mock/cli/", [".okf/mock/cli.md"]),
    ("src/lucille/mock/debug/", [".okf/mock/cli.md"]),
    ("src/lucille/mock/mutation/", [".okf/mock/cli.md"]),
    ("src/lucille/mock/jobstream/", [".okf/mock/cli.md"]),
    ("src/lucille/mock/engine/", [".okf/mock/index.md"]),
    ("src/lucille/mock/project/", [".okf/mock/cli.md"]),
    ("src/lucille/mcp/mock.py", [".okf/mock/cli.md"]),
    ("src/lucille/mock/", [".okf/mock/index.md"]),
    ("tests/mock/", [".okf/mock/testing.md"]),
]
