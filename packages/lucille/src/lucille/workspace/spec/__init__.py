"""Executable business-rule specifications and decision tables (``lu spec``)."""

from __future__ import annotations

from lucille.workspace.spec.cli import main
from lucille.workspace.spec.generator import (
    SPEC_SCHEMA,
    SpecError,
    extract_decision_tables,
    format_json,
    format_markdown,
    format_text,
    generate_spec,
)

__all__ = [
    "SPEC_SCHEMA",
    "SpecError",
    "extract_decision_tables",
    "format_json",
    "format_markdown",
    "format_text",
    "generate_spec",
    "main",
]
