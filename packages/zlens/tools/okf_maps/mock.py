"""OKF staleness map for zlens.mock: source prefix -> the .okf pages that cover it."""

from __future__ import annotations

# First matching prefix wins, so specific paths come before their directory.
# A change is covered when ANY of the matched pages changes with it: mapped
# per package, so the friction stays low (#70).
MATCH = "first"
OKF_LOG = None  # log.md is an archive: it never stands in for a page

OKF_MAP: list[tuple[str, list[str]]] = [
    ("src/zlens/mock/dsl/", [".okf/mock/dsl.md"]),
    ("src/zlens/mock/analysis/", [".okf/mock/analysis.md"]),
    ("src/zlens/mock/splicer/", [".okf/mock/splicer.md"]),
    ("src/zlens/mock/runtime/", [".okf/mock/runtime.md"]),
    ("src/zlens/mock/runner/", [".okf/mock/runtime.md"]),
    ("src/zlens/mock/report/", [".okf/mock/report.md"]),
    ("src/zlens/mock/web/", [".okf/mock/dashboard.md"]),
    ("src/zlens/mock/cli/", [".okf/mock/cli.md"]),
    ("src/zlens/mock/debug/", [".okf/mock/cli.md"]),
    ("src/zlens/mock/mutation/", [".okf/mock/cli.md"]),
    ("src/zlens/mock/jobstream/", [".okf/mock/cli.md"]),
    ("src/zlens/mock/engine/", [".okf/mock/index.md"]),
    ("src/zlens/mock/project/", [".okf/mock/cli.md"]),
    ("src/zlens/mcp/mock.py", [".okf/mock/cli.md"]),
    ("src/zlens/mock/", [".okf/mock/index.md"]),
    ("tests/mock/", [".okf/mock/testing.md"]),
]
