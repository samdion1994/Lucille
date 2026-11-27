"""OKF staleness map for zlens.asm: source prefix -> the .okf pages that cover it."""

from __future__ import annotations

# Every matching prefix contributes; each matched page must change with the source.
MATCH = "all"
OKF_LOG = None

OKF_MAP: list[tuple[str, list[str]]] = [
    ("src/zlens/asm/__init__.py", [".okf/asm/index.md"]),
    ("src/zlens/asm/lexer.py", [".okf/asm/lexer.md"]),
    ("src/zlens/asm/parser.py", [".okf/asm/parser.md"]),
    ("src/zlens/asm/api.py", [".okf/asm/parser.md"]),
    ("src/zlens/asm/cli.py", [".okf/asm/cli.md"]),
    ("src/zlens/asm/models/", [".okf/asm/parser.md"]),
    ("src/zlens/asm/plugins/", [".okf/asm/parser.md"]),
    ("src/zlens/asm/analysis/", [".okf/asm/deps.md"]),
    ("src/zlens/asm/dialects/", [".okf/asm/deps.md"]),
    ("src/zlens/asm/macros/", [".okf/asm/macros.md"]),
    ("tests/asm/", [".okf/asm/testing.md"]),
]
