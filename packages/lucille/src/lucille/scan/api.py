"""The public API of ``lucille.scan``.

Outside ``lucille.scan`` code reaches the scanner through this module or the
package itself; every other module is internal.
"""

from __future__ import annotations

from lucille.scan.call_tree import CallTree, Node, build_tree
from lucille.scan.cli import DEFAULT_DB, main
from lucille.scan.entry_points import (
    EntryPoint,
    ScanGraph,
    find_entry_points,
    load_graph,
)
from lucille.scan.map_cli import call_tree_main, entry_points_main
from lucille.scan.metrics_cli import main as metrics_main
from lucille.scan.metrics_cli import open_database as open_metrics_database
from lucille.scan.metrics_cli import stale_files
from lucille.scan.mock_results import find_suites
from lucille.scan.model import (
    CONNECTION_TYPES,
    RESOLUTIONS,
    Connection,
    ScannedFile,
    ScanSummary,
)
from lucille.scan.progress import ProgressLine
from lucille.scan.runner import scan_repository

__all__ = [
    "CONNECTION_TYPES",
    "DEFAULT_DB",
    "RESOLUTIONS",
    "CallTree",
    "Connection",
    "EntryPoint",
    "Node",
    "ProgressLine",
    "ScanGraph",
    "ScanSummary",
    "ScannedFile",
    "build_tree",
    "call_tree_main",
    "entry_points_main",
    "find_entry_points",
    "find_suites",
    "load_graph",
    "main",
    "metrics_main",
    "open_metrics_database",
    "scan_repository",
    "stale_files",
]
