"""OKF staleness map for zlens.core: source prefix -> the .okf pages that cover it."""

from __future__ import annotations

# Every matching prefix contributes; each matched page must change with the source.
MATCH = "all"
OKF_LOG = None

OKF_MAP: list[tuple[str, list[str]]] = [
    ("src/zlens/core/__init__.py", [".okf/core/index.md"]),
    ("src/zlens/core/config.py", [".okf/core/config.md"]),
    ("src/zlens/core/lines.py", [".okf/core/modules.md"]),
    ("src/zlens/core/ast.py", [".okf/core/modules.md"]),
    ("src/zlens/core/errors.py", [".okf/core/modules.md"]),
    ("src/zlens/core/location.py", [".okf/core/modules.md"]),
    ("src/zlens/core/recovery.py", [".okf/core/modules.md"]),
    ("src/zlens/core/severity.py", [".okf/core/modules.md"]),
    ("src/zlens/core/exit_codes.py", [".okf/core/modules.md"]),
    ("src/zlens/core/paths.py", [".okf/core/modules.md"]),
    ("src/zlens/core/discovery.py", [".okf/core/modules.md"]),
    ("src/zlens/core/profiling.py", [".okf/core/modules.md"]),
    ("src/zlens/core/output/", [".okf/core/output.md"]),
    ("src/zlens/core/closed_stdout.py", [".okf/core/modules.md"]),
    ("src/zlens/core/cli_flags.py", [".okf/core/cli-flags.md"]),
    ("src/zlens/core/frontend.py", [".okf/core/modules.md"]),
    ("src/zlens/core/isolated.py", [".okf/core/modules.md"]),
    ("src/zlens/core/state.py", [".okf/core/modules.md"]),
    ("src/zlens/core/source_io.py", [".okf/core/modules.md"]),
    ("src/zlens/core/lazy.py", [".okf/core/modules.md"]),
    ("src/zlens/core/build_fingerprint.py", [".okf/core/modules.md"]),
    ("src/zlens/core/_legacy_yaml.py", [".okf/core/config.md"]),
    ("tests/core/", [".okf/core/testing.md"]),
]
