"""The public API of ``zlens.scan``.

Outside ``zlens.scan`` code reaches the scanner through this module or the
package itself; every other module is internal.
"""

from __future__ import annotations

from zlens.scan.call_tree import CallTree, Node, build_tree
from zlens.scan.cli import main
from zlens.scan.entry_points import EntryPoint, ScanGraph, find_entry_points, load_graph
from zlens.scan.map_cli import call_tree_main, entry_points_main
from zlens.scan.model import (
    CONNECTION_TYPES,
    RESOLUTIONS,
    Connection,
    ScannedFile,
    ScanSummary,
)
from zlens.scan.progress import ProgressLine
from zlens.scan.runner import scan_repository

__all__ = [
    "CONNECTION_TYPES",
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
    "load_graph",
    "main",
    "scan_repository",
]
