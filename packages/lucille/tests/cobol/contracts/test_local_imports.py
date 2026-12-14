"""``lucille.cobol`` imports at module level, not inside functions.

A function-local import hides a module's real dependencies from readers,
from import-linter and from ``test_layer_dependencies``'s eager-cycle check,
and it was mostly used to dodge a cycle that no longer exists. This test reads
every function body under ``src/lucille/cobol/`` with :mod:`ast` and fails on an
import there unless it is allowed below, with the reason it must stay lazy.
An allowance that no longer matches any import also fails, so the lists only
shrink.

Allowed without listing: a module ``__getattr__`` (PEP 562 lazy facades and
deprecated aliases). Imports under ``TYPE_CHECKING`` run nothing and are
not counted.
"""

from __future__ import annotations

import ast
from pathlib import Path

import pytest

pytestmark = pytest.mark.contract

ROOT = Path(__file__).resolve().parents[3] / "src" / "lucille" / "cobol"

#: Top-level components (a subpackage, or a module's file name) whose
#: functions may import lazily -> why. These sit at the top of the layer
#: stack and load a command's or a tool's stack only when it runs, so that
#: ``lu cobol --help`` or one MCP tool does not import every analyzer.
#: Nothing below them imports them (``test_layer_dependencies``), so their
#: lazy imports cannot hide a cycle.
LAZY_COMPONENTS: dict[str, str] = {
    "cli": "each subcommand loads its own stack on demand",
    "portfolio.py": "an analyzer is imported only when the scan runs it",
    "config": "reading a project config must not import lucille.cobol.analysis",
    "jcl": "importing the JCL bindings must not load lucille.jcl until used",
}

#: ``(path relative to lucille/cobol/, function name)`` -> why it stays lazy.
ALLOWED: dict[tuple[str, str], str] = {
    # ProgramContext builds the xref and the flow graph on first use, and
    # both analyzers import ProgramContext.
    ("analysis/context.py", "xref"): "xref imports context",
    ("analysis/context.py", "flow"): "program_flow.analyzer imports context",
    ("analysis/context.py", "dynamic_calls"): "value_tracker -> xref -> context",
    # normalize and source_format import each other's helpers.
    ("_source_text/normalize.py", "_fixed_format_directive_text"): (
        "source_format imports normalize at module scope"
    ),
    ("_source_text/normalize.py", "_fixed_format_lines"): (
        "source_format imports normalize at module scope"
    ),
    ("_source_text/source_format.py", "normalize_with_recovery"): (
        "normalize imports source_format"
    ),
    ("lexer.py", "_tokenize_source"): "only fixed-format input needs the normalizer",
    ("batch.py", "parse_files_with_copybooks"): (
        "only --skip-missing-copybooks needs the stand-ins, whose folder is "
        "globbed on import"
    ),
    ("preprocess/copy_statement_parser.py", "_cobol_reserved_words"): (
        "the lexer imports the preprocess package"
    ),
    ("_facts_cache.py", "_connect_db"): (
        "psycopg is the optional lucille[postgres] extra: imported only when "
        "a PostgreSQL cache is opened"
    ),
}


def _component(rel: str) -> str:
    return rel.split("/", 1)[0]


def _is_type_checking(node: ast.AST) -> bool:
    return isinstance(node, ast.If) and "TYPE_CHECKING" in ast.unparse(node.test)


def _local_imports() -> dict[tuple[str, str], list[int]]:
    found: dict[tuple[str, str], list[int]] = {}
    for path in sorted(ROOT.rglob("*.py")):
        rel = path.relative_to(ROOT).as_posix()
        tree = ast.parse(path.read_text(encoding="utf-8"), filename=str(path))
        for func in ast.walk(tree):
            if not isinstance(func, ast.FunctionDef | ast.AsyncFunctionDef):
                continue
            if func.name == "__getattr__":
                continue
            skip = {
                id(n)
                for guard in ast.walk(func)
                if _is_type_checking(guard)
                for n in ast.walk(guard)
            }
            for node in ast.walk(func):
                if (
                    isinstance(node, ast.Import | ast.ImportFrom)
                    and id(node) not in skip
                ):
                    found.setdefault((rel, func.name), []).append(node.lineno)
    return found


def test_no_new_function_local_imports() -> None:
    unexpected = sorted(
        f"{rel}:{lines[0]} in {name}()"
        for (rel, name), lines in _local_imports().items()
        if (rel, name) not in ALLOWED and _component(rel) not in LAZY_COMPONENTS
    )
    assert not unexpected, (
        "import at module level instead (or allow the function in "
        f"ALLOWED with the reason it must stay lazy): {unexpected}"
    )


def test_allowances_are_still_used() -> None:
    found = _local_imports()
    stale = sorted(map(str, set(ALLOWED) - set(found)))
    stale += sorted(
        c for c in LAZY_COMPONENTS if not any(_component(r) == c for r, _ in found)
    )
    assert not stale, f"drop these allowances: {stale}"
