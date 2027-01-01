"""PR change-risk and affected-test CI gate (``lu pr-impact``).

Computes blast radius, COBOL business-rule diffs, ``.cut`` mock test coverage
(and optional execution via ``lu mock run``), and a deterministic change-risk
rating for a pull request or explicit file list.
"""

from __future__ import annotations

from lucille.workspace.pr_impact.analyzer import (
    RISK_LEVELS,
    PrImpactError,
    analyze_pr_impact,
    format_json,
    format_markdown,
    format_text,
)
from lucille.workspace.pr_impact.cli import main

__all__ = [
    "RISK_LEVELS",
    "PrImpactError",
    "analyze_pr_impact",
    "format_json",
    "format_markdown",
    "format_text",
    "main",
]
