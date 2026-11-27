"""`zlens.mock.runner` (the LegacyLens oracle worker) stays a separable
component (tech-debt audit 2026-11-06, item 11).

It runs uploaded, untrusted COBOL and speaks a backend's HTTP protocol --
a different threat model from the local testing CLI. It is kept apart by
two rules, pinned here so the boundary cannot erode silently:

* nothing in the testing CLI imports it, except the `runner` subcommand's
  own lazy import;
* it reaches the rest of zlens mock only through the `zlens mock` command
  line it runs as a subprocess, plus the few leaf helpers listed below.

Splitting it into its own distribution then needs no untangling.
"""

from __future__ import annotations

import ast
from pathlib import Path

PACKAGE = Path(__file__).resolve().parents[3] / "src/zlens/mock"
RUNNER = PACKAGE / "runner"

#: Modules outside `zlens.mock.runner` that may import it.
ALLOWED_IMPORTERS = {"zlens.mock.cli.main", "zlens.mock.cli.commands.runner"}

#: zlens mock modules (outside the runner) the runner may import.
ALLOWED_DEPENDENCIES = {"zlens.mock", "zlens.mock.runtime._proc"}


def _module_name(path: Path) -> str:
    rel = path.relative_to(PACKAGE.parent.parent).with_suffix("")
    parts = list(rel.parts)
    if parts[-1] == "__init__":
        parts.pop()
    return ".".join(parts)


def _imported_modules(path: Path) -> set[str]:
    tree = ast.parse(path.read_text(encoding="utf-8"))
    found: set[str] = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            found.update(alias.name for alias in node.names)
        elif isinstance(node, ast.ImportFrom) and node.module and node.level == 0:
            found.add(node.module)
    return found


def test_only_the_runner_command_imports_the_runner():
    offenders = {
        _module_name(path)
        for path in PACKAGE.rglob("*.py")
        if RUNNER not in path.parents
        and any(
            m == "zlens.mock.runner" or m.startswith("zlens.mock.runner.")
            for m in _imported_modules(path)
        )
    }
    assert offenders <= ALLOWED_IMPORTERS, offenders - ALLOWED_IMPORTERS


def test_the_runner_depends_on_no_testing_cli_internals():
    used = {
        m
        for path in RUNNER.rglob("*.py")
        for m in _imported_modules(path)
        if (m == "zlens.mock" or m.startswith("zlens.mock."))
        and not (m == "zlens.mock.runner" or m.startswith("zlens.mock.runner."))
    }
    assert used <= ALLOWED_DEPENDENCIES, used - ALLOWED_DEPENDENCIES
