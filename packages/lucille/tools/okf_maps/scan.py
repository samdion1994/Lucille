"""OKF staleness map for lucille.scan: source prefix -> the .okf pages that cover it."""

from __future__ import annotations

# The first matching prefix wins; the change is covered when its page changes
# with it.
MATCH = "first"
OKF_LOG = None  # log.md is an archive: it never stands in for a page

OKF_MAP: list[tuple[str, list[str]]] = [
    ("src/lucille/scan/", [".okf/scan/index.md"]),
    ("tests/scan/", [".okf/scan/index.md"]),
]
