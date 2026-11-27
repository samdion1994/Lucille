"""Business rules and complexity per COBOL program, for the map's modes.

The scan finds them while it parses each program (``lucille.scan.rules``) and
stores them in its ``business_rules`` and ``program_metrics`` tables; the
map reads those (``scan_data.load_scan``) and parses nothing again:

- the validations and calculations, each as one plain sentence where the
  program says it itself (the message a validation shows), else the
  condition or formula as written (``from: code``), with its paragraph,
  line and copybook. Decisions are counted, not listed. Analyst mode shows
  them (``ui/20-rules.js``);
- the highest and total cyclomatic complexity and the paragraph with the
  highest, for Developer and Architect.

A scan older than schema 4 has neither; the map then shows none.
"""

from __future__ import annotations

from typing import Any

from lucille.workspace.floorplan.scan_data import ScanData

#: Rules shown per program, at most (validations first, then calculations).
MAX_RULES = 60


def build_rules(scan: ScanData) -> tuple[dict[str, Any], dict[str, Any]]:
    """Per COBOL program path: its rules (``graph.rules``, at most
    :data:`MAX_RULES` each, with the counts of all) and its complexity
    (folded into ``graph.code``)."""
    rules: dict[str, Any] = {}
    complexity: dict[str, Any] = {}
    for path, found in scan.rules.items():
        rows = found.get("rules", [])
        counts = found.get("counts", {})
        if rows or any(counts.values()):
            rules[path] = {
                "rules": [list(r) for r in rows[:MAX_RULES]],
                "counts": counts,
            }
        if found.get("complexity"):
            complexity[path] = found["complexity"]
    return rules, complexity
