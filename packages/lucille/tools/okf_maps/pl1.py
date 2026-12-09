"""OKF staleness map for lucille.pl1: source prefix -> the .okf pages that cover it."""

from __future__ import annotations

# Every matching prefix contributes; each matched page must change with the source.
MATCH = "all"
OKF_LOG = None

OKF_MAP: list[tuple[str, list[str]]] = [
    ("src/lucille/pl1/__init__.py", [".okf/pl1/index.md"]),
    ("src/lucille/pl1/lexer.py", [".okf/pl1/lexer.md"]),
    ("src/lucille/pl1/parser.py", [".okf/pl1/parser.md"]),
    ("src/lucille/pl1/parsers/", [".okf/pl1/parser.md"]),
    ("src/lucille/pl1/models/", [".okf/pl1/ast-models.md"]),
    ("src/lucille/pl1/_errors.py", [".okf/pl1/parser.md"]),
    ("src/lucille/pl1/batch.py", [".okf/pl1/parser.md"]),
    ("src/lucille/pl1/api.py", [".okf/pl1/parser.md"]),
    ("src/lucille/pl1/_margins.py", [".okf/pl1/parser.md"]),
    ("src/lucille/pl1/_preprocess.py", [".okf/pl1/parser.md"]),
    ("src/lucille/pl1/_source_manager.py", [".okf/pl1/parser.md"]),
    ("src/lucille/pl1/plugins/", [".okf/pl1/parser.md"]),
    ("src/lucille/pl1/cli/", [".okf/pl1/cli.md"]),
    ("tests/pl1/", [".okf/pl1/testing.md"]),
]
