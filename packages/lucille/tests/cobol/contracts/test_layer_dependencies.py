"""The package's layers depend one way: each layer imports only layers below it.

The pipeline is preprocess -> lex -> parse -> AST, with analyzers, generators
and the front ends (scan, config, CLI, MCP) reading the AST. This test reads
every ``import`` in ``src/lucille/cobol/`` (module level, inside functions, and
under ``TYPE_CHECKING``) with :mod:`ast`, plus the targets of each
``lucille.core.lazy.lazy_exports`` map (lazy edges), maps each module to its layer, and
fails on an import that points up the stack, or on a cycle between layers.

A handful of upward imports are known and deliberate; each sits in
``KNOWN_UPWARD`` with the reason it exists. An entry that no longer matches
any import also fails, so the list shrinks when one is fixed.

Why a test and not a convention: the analysis <-> generators cycle broke
first-touch imports with "partially initialized module" three times before
the package ``__init__`` files went lazy (see ``src/lucille/cobol/generators/
__init__.py``). This keeps new back-edges from appearing silently.
"""

from __future__ import annotations

import ast
import importlib.util
from collections import defaultdict
from dataclasses import dataclass
from pathlib import Path

import pytest

pytestmark = pytest.mark.contract

PACKAGE = "lucille.cobol"
ROOT = Path(__file__).resolve().parents[3] / "src" / "lucille" / "cobol"

#: Layer of each top-level component of ``lucille.cobol`` (a subpackage or a
#: top-level module; ``""`` is the package facade, ``src/lucille/cobol/__init__.py``).
#: A module may import its own component, and any component on a lower or
#: equal layer; equal layers must still not form a cycle.
LAYERS: dict[str, int] = {
    # Leaves: no lucille.cobol imports, or only other leaves.
    "_errors": 0,
    "_lines": 0,
    "_literals": 0,
    "_sql_comments": 0,
    "_storage": 0,
    "_file_limits": 0,
    # Stamped per-file entries on disk: reads lucille.core only.
    "_facts_cache": 0,
    "_source_directive": 0,
    "_version": 0,
    "_vocabulary": 0,
    "_suffixes": 0,
    "_source_text": 0,
    "profiling": 0,
    "jcl": 0,
    "plugins": 1,
    # The AST.
    "models": 2,
    # Tokens and dialect tables.
    "lexer": 3,
    "dialects": 3,
    # Source preprocessing (tokenizes COPY / REPLACE text) and parser core.
    "preprocess": 4,
    "frontend": 4,
    # Parsing.
    "parsers": 5,
    "parser": 6,
    "batch": 7,
    "deps": 7,
    # Record layout: byte facts both analyzers and generators read.
    "layout": 8,
    # Readers of the AST.
    "analysis": 9,
    "generators": 10,
    # Multi-file analysis and front ends.
    "portfolio": 12,
    "config": 13,
    "cli": 15,
    "": 16,
    # The public modules for the other languages: re-exports only.
    "api": 16,
    "ast": 16,
    "__main__": 17,
}


@dataclass(frozen=True)
class Known:
    """An upward import that is allowed, with the reason it exists."""

    source: str  # module prefix doing the import
    target: str  # module prefix imported
    eager_ok: bool  # may it run at module import time?
    reason: str


KNOWN_UPWARD: tuple[Known, ...] = ()


@dataclass(frozen=True)
class Edge:
    source: str
    target: str
    line: int
    kind: str  # "eager", "lazy" (inside a function) or "typing"


def _module_name(path: Path) -> str:
    rel = path.relative_to(ROOT.parents[1]).with_suffix("")
    parts = list(rel.parts)
    if parts[-1] == "__init__":
        parts.pop()
    return ".".join(parts)


def _in_package(module: str) -> bool:
    return module == PACKAGE or module.startswith(PACKAGE + ".")


def _component(module: str) -> str:
    parts = module.split(".")
    return parts[2] if len(parts) > 2 else ""


def _resolve(module: str, is_pkg: bool, level: int, name: str | None) -> str:
    """The absolute name a relative ``from`` import in *module* refers to."""
    base = module.split(".")
    if not is_pkg:
        base = base[:-1]
    if level > 1:
        base = base[: len(base) - (level - 1)]
    return ".".join(base + ([name] if name else []))


def _imports_of(module: str, path: Path, modules: set[str]) -> list[Edge]:
    """Every lucille.cobol import in *path*, tagged eager / lazy / typing.

    ``from pkg import sub`` where ``pkg.sub`` is a module is an edge to that
    submodule, not to ``pkg`` (``from . import _help`` names a sibling)."""
    is_pkg = path.name == "__init__.py"
    edges: list[Edge] = []

    def visit(node: ast.AST, kind: str) -> None:
        for child in ast.iter_child_nodes(node):
            if isinstance(child, ast.If) and "TYPE_CHECKING" in ast.unparse(child.test):
                for stmt in child.body:
                    visit(ast.Module(body=[stmt], type_ignores=[]), "typing")
                for stmt in child.orelse:
                    visit(ast.Module(body=[stmt], type_ignores=[]), kind)
            elif isinstance(child, ast.Import):
                for alias in child.names:
                    if _in_package(alias.name):
                        edges.append(Edge(module, alias.name, child.lineno, kind))
            elif isinstance(child, ast.ImportFrom):
                target = (
                    _resolve(module, is_pkg, child.level, child.module)
                    if child.level
                    else child.module or ""
                )
                if not _in_package(target):
                    continue
                for alias in child.names:
                    sub = f"{target}.{alias.name}"
                    edges.append(
                        Edge(
                            module,
                            sub if sub in modules else target,
                            child.lineno,
                            kind,
                        )
                    )
            elif isinstance(child, ast.FunctionDef | ast.AsyncFunctionDef):
                visit(child, "lazy" if kind == "eager" else kind)
            else:
                visit(child, kind)

    visit(ast.parse(path.read_text(encoding="utf-8"), filename=str(path)), "eager")
    return edges


def _lazy_export_edges() -> list[Edge]:
    """The modules ``lazy_exports`` maps import by name, as lazy edges
    (read by ``tools/lazy_exports_reader.py``)."""
    package = ROOT.parents[2]
    spec = importlib.util.spec_from_file_location(
        "lazy_exports_reader", package / "tools" / "lazy_exports_reader.py"
    )
    assert spec is not None and spec.loader is not None
    reader = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(reader)
    targets, _ = reader.read(ROOT.parents[1])
    edges = []
    for target in targets:
        source = _module_name(ROOT.parents[1] / "lucille" / target.path)
        if _in_package(source) and _in_package(target.module):
            edges.append(Edge(source, target.module, target.line, "lazy"))
    return edges


def _collect_edges() -> list[Edge]:
    modules = {_module_name(p): p for p in ROOT.rglob("*.py")}
    return [
        edge
        for name, path in sorted(modules.items())
        for edge in _imports_of(name, path, set(modules))
    ] + _lazy_export_edges()


EDGES = _collect_edges()


def _matches(known: Known, edge: Edge) -> bool:
    def under(module: str, prefix: str) -> bool:
        return module == prefix or module.startswith(prefix + ".")

    return under(edge.source, known.source) and under(edge.target, known.target)


def _allowed(edge: Edge) -> bool:
    return any(
        _matches(k, edge) and (k.eager_ok or edge.kind != "eager") for k in KNOWN_UPWARD
    )


def test_every_component_has_a_layer() -> None:
    components = {_component(e.source) for e in EDGES} | {
        _component(_module_name(p)) for p in ROOT.rglob("*.py")
    }
    missing = sorted(c for c in components if c not in LAYERS)
    assert not missing, f"add these to LAYERS: {missing}"


def test_imports_point_down_the_layers() -> None:
    upward = []
    for edge in EDGES:
        src, dst = _component(edge.source), _component(edge.target)
        if src == dst or dst not in LAYERS or src not in LAYERS:
            continue
        if LAYERS[dst] > LAYERS[src] and not _allowed(edge):
            upward.append(
                f"{edge.source}:{edge.line} imports {edge.target} ({edge.kind}): "
                f"{src or 'lucille.cobol'} (layer {LAYERS[src]}) -> "
                f"{dst or 'lucille.cobol'} (layer {LAYERS[dst]})"
            )
    assert not upward, "upward imports:\n" + "\n".join(upward)


def test_no_cycle_between_components() -> None:
    graph: dict[str, set[str]] = defaultdict(set)
    for edge in EDGES:
        src, dst = _component(edge.source), _component(edge.target)
        if src != dst and not _allowed(edge):
            graph[src].add(dst)

    seen: set[str] = set()
    stack: list[str] = []

    def walk(node: str) -> list[str] | None:
        if node in stack:
            return stack[stack.index(node) :] + [node]
        if node in seen:
            return None
        seen.add(node)
        stack.append(node)
        for nxt in sorted(graph.get(node, ())):
            cycle = walk(nxt)
            if cycle:
                return cycle
        stack.pop()
        return None

    for start in sorted(graph):
        cycle = walk(start)
        assert cycle is None, "cycle: " + " -> ".join(
            c or "lucille.cobol" for c in cycle
        )


def test_known_upward_imports_still_exist() -> None:
    """A fixed exception must leave the list, so it cannot quietly return."""
    stale = [k for k in KNOWN_UPWARD if not any(_matches(k, e) for e in EDGES)]
    assert stale == [], "no longer imported, remove from KNOWN_UPWARD: " + ", ".join(
        f"{k.source} -> {k.target}" for k in stale
    )


def test_no_eager_cycle_between_modules() -> None:
    """No two modules import each other at module load, directly or around
    a loop. Such a loop works in one import order and fails with "partially
    initialized module" in another: ``preprocess/__init__`` re-exported
    ``copybook_expander``, which imported names back from
    ``preprocess/__init__`` instead of from ``_normalize``. (A package
    ``__init__`` importing its own submodules is fine; the submodule
    importing names back from the package is the loop.)"""
    modules = {_module_name(p) for p in ROOT.rglob("*.py")}

    def deepest(target: str) -> str:
        while target not in modules and "." in target:
            target = target.rsplit(".", 1)[0]
        return target

    graph: dict[str, set[str]] = defaultdict(set)
    for edge in EDGES:
        if edge.kind == "eager":
            target = deepest(edge.target)
            if target != edge.source:
                graph[edge.source].add(target)

    # Iterative Tarjan: any strongly connected component of size > 1 is a loop.
    index: dict[str, int] = {}
    low: dict[str, int] = {}
    on_stack: set[str] = set()
    stack: list[str] = []
    loops: list[list[str]] = []
    counter = 0
    for root in sorted(graph):
        if root in index:
            continue
        work = [(root, iter(sorted(graph[root])))]
        index[root] = low[root] = counter
        counter += 1
        stack.append(root)
        on_stack.add(root)
        while work:
            node, children = work[-1]
            child = next(children, None)
            if child is not None:
                if child not in index:
                    index[child] = low[child] = counter
                    counter += 1
                    stack.append(child)
                    on_stack.add(child)
                    work.append((child, iter(sorted(graph.get(child, ())))))
                elif child in on_stack:
                    low[node] = min(low[node], index[child])
                continue
            work.pop()
            if work:
                low[work[-1][0]] = min(low[work[-1][0]], low[node])
            if low[node] == index[node]:
                component = []
                while True:
                    member = stack.pop()
                    on_stack.discard(member)
                    component.append(member)
                    if member == node:
                        break
                if len(component) > 1:
                    loops.append(sorted(component))
    assert not loops, "eager import loops:\n" + "\n".join(map(str, loops))
