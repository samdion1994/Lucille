"""OKF staleness map for lucille.cli: source prefix -> the .okf pages that cover it."""

from __future__ import annotations

# The first matching prefix wins; the change is covered when its page changes
# with it.
MATCH = "first"
OKF_LOG = None  # no archive log stands in for a page

OKF_MAP: list[tuple[str, list[str]]] = [
    ("src/lucille/cli/", [".okf/cli/index.md"]),
    ("tests/cli/", [".okf/cli/index.md"]),
]
