"""Self-benchmark command (``lucille bench``) for enterprise mainframes."""

from __future__ import annotations

from lucille.workspace.bench.cli import main
from lucille.workspace.bench.model import SCHEMA_VERSION, BenchOptions, BenchReport
from lucille.workspace.bench.runner import run_benchmark

__all__ = [
    "SCHEMA_VERSION",
    "BenchOptions",
    "BenchReport",
    "main",
    "run_benchmark",
]
