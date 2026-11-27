"""OKF staleness map for lucille.asm: source prefix -> the .okf pages that cover it."""

from __future__ import annotations

# Every matching prefix contributes; each matched page must change with the source.
MATCH = "all"
OKF_LOG = None

OKF_MAP: list[tuple[str, list[str]]] = [
    ("src/lucille/asm/__init__.py", [".okf/asm/index.md"]),
    ("src/lucille/asm/lexer.py", [".okf/asm/lexer.md"]),
    ("src/lucille/asm/parser.py", [".okf/asm/parser.md"]),
    ("src/lucille/asm/api.py", [".okf/asm/parser.md"]),
    ("src/lucille/asm/cli.py", [".okf/asm/cli.md"]),
    ("src/lucille/asm/models/", [".okf/asm/parser.md"]),
    ("src/lucille/asm/plugins/", [".okf/asm/parser.md"]),
    ("src/lucille/asm/analysis/", [".okf/asm/deps.md"]),
    ("src/lucille/asm/dialects/", [".okf/asm/deps.md"]),
    ("src/lucille/asm/macros/", [".okf/asm/macros.md"]),
    ("tests/asm/", [".okf/asm/testing.md"]),
]
