"""OKF staleness map for lucille.core: source prefix -> the .okf pages that cover it."""

from __future__ import annotations

# Every matching prefix contributes; each matched page must change with the source.
MATCH = "all"
OKF_LOG = None

OKF_MAP: list[tuple[str, list[str]]] = [
    ("src/lucille/core/__init__.py", [".okf/core/index.md"]),
    ("src/lucille/core/config.py", [".okf/core/config.md"]),
    ("src/lucille/core/wrappers.py", [".okf/core/wrappers.md"]),
    ("src/lucille/core/lines.py", [".okf/core/modules.md"]),
    ("src/lucille/core/ast.py", [".okf/core/modules.md"]),
    ("src/lucille/core/errors.py", [".okf/core/modules.md"]),
    ("src/lucille/core/location.py", [".okf/core/modules.md"]),
    ("src/lucille/core/recovery.py", [".okf/core/modules.md"]),
    ("src/lucille/core/severity.py", [".okf/core/modules.md"]),
    ("src/lucille/core/exit_codes.py", [".okf/core/modules.md"]),
    ("src/lucille/core/selfexec.py", [".okf/core/modules.md"]),
    ("src/lucille/core/paths.py", [".okf/core/modules.md"]),
    ("src/lucille/core/discovery.py", [".okf/core/modules.md"]),
    ("src/lucille/core/profiling.py", [".okf/core/modules.md"]),
    ("src/lucille/core/output/", [".okf/core/output.md"]),
    ("src/lucille/core/closed_stdout.py", [".okf/core/modules.md"]),
    ("src/lucille/core/interrupt.py", [".okf/core/modules.md"]),
    ("src/lucille/core/atomic_write.py", [".okf/core/modules.md"]),
    ("src/lucille/core/cli_flags.py", [".okf/core/cli-flags.md"]),
    ("src/lucille/core/frontend.py", [".okf/core/modules.md"]),
    ("src/lucille/core/isolated.py", [".okf/core/modules.md"]),
    ("src/lucille/core/state.py", [".okf/core/modules.md"]),
    ("src/lucille/core/workdir.py", [".okf/core/modules.md"]),
    ("src/lucille/core/hook_budget.py", [".okf/core/modules.md"]),
    ("src/lucille/core/source_io.py", [".okf/core/modules.md"]),
    ("src/lucille/core/preprocessors.py", [".okf/core/modules.md"]),
    ("src/lucille/core/tracing.py", [".okf/core/modules.md"]),
    ("src/lucille/core/lazy.py", [".okf/core/modules.md"]),
    ("src/lucille/core/build_fingerprint.py", [".okf/core/modules.md"]),
    ("src/lucille/core/db.py", [".okf/core/modules.md"]),
    ("src/lucille/core/ai.py", [".okf/core/modules.md"]),
    ("src/lucille/core/caveats.py", [".okf/core/modules.md"]),
    ("src/lucille/core/_legacy_yaml.py", [".okf/core/config.md"]),
    ("tests/core/", [".okf/core/testing.md"]),
]
