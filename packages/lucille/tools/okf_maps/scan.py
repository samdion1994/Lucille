"""OKF staleness map for lucille.scan: source prefix -> the .okf pages that cover it."""

from __future__ import annotations

# The first matching prefix wins; the change is covered when its page changes
# with it.
MATCH = "first"
OKF_LOG = None  # log.md is an archive: it never stands in for a page

OKF_MAP: list[tuple[str, list[str]]] = [
    (
        "src/lucille/scan/discover.py",
        [".okf/scan/extraction.md", ".okf/scan/index.md"],
    ),
    ("src/lucille/scan/cobol", [".okf/scan/extraction.md", ".okf/scan/index.md"]),
    (
        "src/lucille/scan/cics_text.py",
        [".okf/scan/extraction.md", ".okf/scan/index.md"],
    ),
    ("src/lucille/scan/ims_args.py", [".okf/scan/extraction.md", ".okf/scan/index.md"]),
    ("src/lucille/scan/pl1.py", [".okf/scan/extraction.md", ".okf/scan/index.md"]),
    ("src/lucille/scan/asm.py", [".okf/scan/extraction.md", ".okf/scan/index.md"]),
    ("src/lucille/scan/rexx.py", [".okf/scan/extraction.md", ".okf/scan/index.md"]),
    ("src/lucille/scan/defs.py", [".okf/scan/extraction.md", ".okf/scan/index.md"]),
    ("src/lucille/scan/jcl", [".okf/scan/extraction.md", ".okf/scan/index.md"]),
    ("src/lucille/scan/nearest.py", [".okf/scan/extraction.md", ".okf/scan/index.md"]),
    ("src/lucille/scan/datasets.py", [".okf/scan/extraction.md", ".okf/scan/index.md"]),
    ("src/lucille/scan/resolve.py", [".okf/scan/extraction.md", ".okf/scan/index.md"]),
    ("src/lucille/scan/systems.py", [".okf/scan/extraction.md", ".okf/scan/index.md"]),
    ("src/lucille/scan/rules.py", [".okf/scan/extraction.md", ".okf/scan/index.md"]),
    ("src/lucille/scan/traits.py", [".okf/scan/extraction.md", ".okf/scan/index.md"]),
    (
        "src/lucille/scan/store.py",
        [".okf/scan/storage-and-incremental.md", ".okf/scan/index.md"],
    ),
    (
        "src/lucille/scan/db.py",
        [".okf/scan/storage-and-incremental.md", ".okf/scan/index.md"],
    ),
    (
        "src/lucille/scan/runner.py",
        [".okf/scan/storage-and-incremental.md", ".okf/scan/index.md"],
    ),
    (
        "src/lucille/scan/context.py",
        [".okf/scan/storage-and-incremental.md", ".okf/scan/index.md"],
    ),
    (
        "src/lucille/scan/progress.py",
        [".okf/scan/storage-and-incremental.md", ".okf/scan/index.md"],
    ),
    (
        "src/lucille/scan/cli.py",
        [".okf/scan/storage-and-incremental.md", ".okf/scan/index.md"],
    ),
    (
        "src/lucille/scan/timing.py",
        [".okf/scan/storage-and-incremental.md", ".okf/scan/index.md"],
    ),
    (
        "src/lucille/scan/lock.py",
        [".okf/scan/storage-and-incremental.md", ".okf/scan/index.md"],
    ),
    (
        "src/lucille/scan/results.py",
        [".okf/scan/storage-and-incremental.md", ".okf/scan/index.md"],
    ),
    (
        "src/lucille/scan/entry_points.py",
        [".okf/scan/flows-metrics-relations.md", ".okf/scan/index.md"],
    ),
    (
        "src/lucille/scan/call_tree.py",
        [".okf/scan/flows-metrics-relations.md", ".okf/scan/index.md"],
    ),
    (
        "src/lucille/scan/flows.py",
        [".okf/scan/flows-metrics-relations.md", ".okf/scan/index.md"],
    ),
    (
        "src/lucille/scan/map_cli.py",
        [".okf/scan/flows-metrics-relations.md", ".okf/scan/index.md"],
    ),
    (
        "src/lucille/scan/measures.py",
        [".okf/scan/flows-metrics-relations.md", ".okf/scan/index.md"],
    ),
    (
        "src/lucille/scan/metrics",
        [".okf/scan/flows-metrics-relations.md", ".okf/scan/index.md"],
    ),
    (
        "src/lucille/scan/mock_results.py",
        [".okf/scan/flows-metrics-relations.md", ".okf/scan/index.md"],
    ),
    (
        "src/lucille/scan/summaries.py",
        [".okf/scan/flows-metrics-relations.md", ".okf/scan/index.md"],
    ),
    (
        "src/lucille/scan/findings.py",
        [".okf/scan/flows-metrics-relations.md", ".okf/scan/index.md"],
    ),
    (
        "src/lucille/scan/reachability.py",
        [".okf/scan/flows-metrics-relations.md", ".okf/scan/index.md"],
    ),
    (
        "src/lucille/scan/relations.py",
        [".okf/scan/flows-metrics-relations.md", ".okf/scan/index.md"],
    ),
    (
        "src/lucille/scan/testdata/",
        [".okf/scan/flows-metrics-relations.md", ".okf/scan/index.md"],
    ),
    ("src/lucille/scan/", [".okf/scan/index.md"]),
    ("tests/scan/", [".okf/scan/index.md"]),
]
