"""Self-benchmark command (``zlens bench``) for enterprise mainframes."""

from __future__ import annotations

from zlens.workspace.bench.cli import main
from zlens.workspace.bench.model import SCHEMA_VERSION, BenchOptions, BenchReport
from zlens.workspace.bench.runner import run_benchmark

__all__ = [
    "SCHEMA_VERSION",
    "BenchOptions",
    "BenchReport",
    "main",
    "run_benchmark",
]
