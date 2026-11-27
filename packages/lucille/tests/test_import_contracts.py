"""The import contracts in ``.importlinter`` hold, and their baselines shrink.

``lint-imports`` runs in the pre-commit hook and in CI; this test runs it
too, so a plain ``pytest`` enforces the contracts. The contracts started with
``# baseline`` blocks of known violations; they are all gone, and the last
test keeps it that way.
"""

from __future__ import annotations

import re
import subprocess
import sys
from pathlib import Path

import grimp

PKG = Path(__file__).resolve().parents[1]
CONFIG = PKG / ".importlinter"

_ENTRY = re.compile(r"^\s+(lucille[\w.]*)\s+->\s+(lucille[\w.]*)\s*$")


def _baseline_entries() -> list[tuple[str, str]]:
    entries = []
    in_baseline = False
    for line in CONFIG.read_text(encoding="utf-8").splitlines():
        if not line.strip():
            continue
        if not line[0].isspace():
            in_baseline = False
        elif line.strip().startswith("# baseline"):
            in_baseline = True
        elif in_baseline and (match := _ENTRY.match(line)):
            entries.append((match.group(1), match.group(2)))
    return entries


def _import_exists(graph: grimp.ImportGraph, importer: str, imported: str) -> bool:
    # A moved or deleted module is not in the graph, and grimp raises
    # ModuleNotPresent for it; such an entry is stale, not an error.
    if importer not in graph.modules or imported not in graph.modules:
        return False
    return graph.direct_import_exists(importer=importer, imported=imported)


def test_a_missing_module_counts_as_stale() -> None:
    graph = grimp.build_graph("lucille", cache_dir=None)
    assert not _import_exists(graph, "lucille.no_such_module", "lucille.jcl")
    assert not _import_exists(graph, "lucille.jcl", "lucille.no_such_module")


def test_import_contracts_are_kept() -> None:
    result = subprocess.run(
        [
            sys.executable,
            "-c",
            "from importlinter.cli import lint_imports_command; lint_imports_command()",
            "--no-cache",
            "--no-logo",
            str(CONFIG),
        ],
        cwd=PKG,
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        check=False,
    )
    assert result.returncode == 0, result.stdout + result.stderr


def test_no_baseline_is_left() -> None:
    """The controller rewrite removed the last baseline entry; a new
    ``# baseline`` block would mean a contract no longer holds."""
    assert "# baseline [" not in "\n".join(
        line
        for line in CONFIG.read_text(encoding="utf-8").splitlines()
        if line[:1].isspace()
    )
    assert _baseline_entries() == []
