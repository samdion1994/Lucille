"""``architecture.json`` and ``descriptions/*.json``: the map an agent names.

Without ``architecture.json`` the build groups files by kind (``graph``).
With one, its ``nodes`` replace those parts: each file goes to the deepest
node whose ``paths`` globs match it and whose ``exclude`` (inherited by the
node's descendants) does not, a tie at one depth going to the glob with the
longer literal prefix; files no node claims go to an "Unassigned" part. Its
``project``, ``audience``, ``edges``, ``flows`` and ``tour`` replace the
generated ones. The outside parts (DB2 tables, datasets, ...) stay.

``descriptions/<key>.json`` files hold ``{"files": {path: {"name", "d"}},
"routes": {"TRAN <id>": {"name", "d"}}}``; an entry with a description
replaces the generated name and description.

Both formats follow floorplan's (``references/schema.md``) as far as a
mainframe checkout needs; problems are reported by field, as floorplan's
build does, and stop the build.
"""

from __future__ import annotations

import json
import re
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

KINDS = (
    "ui",
    "service",
    "worker",
    "library",
    "feature",
    "data",
    "config",
    "test",
    "script",
    "infra",
    "external",
)
EDGE_KINDS = ("import", "call", "http", "rpc", "event", "queue", "data", "config")
AUDIENCES = ("everyone", "developers")
_ID = re.compile(r"^[A-Za-z0-9_.-]+$")
_MAX_PATTERN = 300


class ArchitectureError(Exception):
    """``architecture.json`` or a descriptions file is not valid; the
    message lists every problem, one per line."""


@dataclass(frozen=True)
class Glob:
    """One compiled ``paths`` / ``exclude`` pattern."""

    pattern: str
    regex: re.Pattern[str]

    @property
    def literal(self) -> int:
        """The length of the pattern before its first wildcard."""
        found = re.search(r"[*?{\[]", self.pattern)
        return found.start() if found else len(self.pattern)


def _glob_part(pattern: str, i: int) -> tuple[str, int]:
    """The regex for the pattern element at *i*, and where the next starts."""
    if pattern.startswith("**/", i):
        return "(?:.*/)?", i + 3
    if pattern.startswith("**", i):
        return ".*", i + 2
    c = pattern[i]
    if c == "*":
        return "[^/]*", i + 1
    if c == "?":
        return "[^/]", i + 1
    if c == "{":
        end = pattern.find("}", i)
        if end < 0:
            raise ValueError('it has a "{" with no "}" to close it')
        options = pattern[i + 1 : end].split(",")
        return "(?:" + "|".join(_glob_body(o) for o in options) + ")", end + 1
    if c == "[":
        return _glob_class(pattern, i)
    return re.escape(c), i + 1


def _glob_class(pattern: str, i: int) -> tuple[str, int]:
    """``[abc]``, ``[a-z]``, ``[!abc]`` (or ``[^abc]``) at *i*: one
    character of the set (never ``/``)."""
    start = i + 1
    negate = pattern[start : start + 1] in ("!", "^")
    if negate:
        start += 1
    # a "]" first in the set is one of its characters
    end = pattern.find("]", start + 1 if pattern[start : start + 1] == "]" else start)
    if end < 0:
        raise ValueError('it has a "[" with no "]" to close it')
    body = "".join("\\" + ch if ch in "\\[]^" else ch for ch in pattern[start:end])
    return f"(?!/)[{'^' if negate else ''}{body}]", end + 1


def _glob_body(pattern: str) -> str:
    out, i = [], 0
    while i < len(pattern):
        part, i = _glob_part(pattern, i)
        out.append(part)
    return "".join(out)


def compile_glob(pattern: str) -> Glob:
    """*pattern* (``**``, ``*``, ``?``, ``{a,b}``, ``[a-z]``; a pattern with no wildcard
    also matches as a directory) as a :class:`Glob`; ValueError when it is
    not valid."""
    pattern = pattern.strip().strip("/")
    if not pattern:
        raise ValueError("it is empty")
    if len(pattern) > _MAX_PATTERN:
        raise ValueError(f"it is longer than {_MAX_PATTERN} characters")
    body = _glob_body(pattern)
    if not re.search(r"[*?{\[]", pattern):
        body += "(?:/.*)?"
    try:
        regex = re.compile(f"^{body}$")
    except re.error as exc:
        raise ValueError(str(exc)) from exc
    return Glob(pattern, regex)


@dataclass
class ArchNode:
    """One validated node."""

    id: str
    label: str
    kind: str
    parent: str | None
    summary: str
    details: str
    paths: list[Glob] = field(default_factory=list)
    exclude: list[Glob] = field(default_factory=list)
    tags: list[str] = field(default_factory=list)


@dataclass
class Architecture:
    """A validated ``architecture.json``."""

    project: dict[str, Any]
    audience: str
    nodes: list[ArchNode]
    edges: list[dict[str, str]]
    flows: list[dict[str, Any]]
    tour: list[dict[str, str]]

    def depth(self, node_id: str) -> int:
        by_id = {n.id: n for n in self.nodes}
        depth, parent = 0, by_id[node_id].parent
        while parent is not None:
            depth, parent = depth + 1, by_id[parent].parent
        return depth

    def excludes(self, node_id: str) -> list[Glob]:
        """The node's own excludes and its ancestors'."""
        by_id = {n.id: n for n in self.nodes}
        out: list[Glob] = []
        current: str | None = node_id
        while current is not None:
            out.extend(by_id[current].exclude)
            current = by_id[current].parent
        return out


def _strings(value: Any) -> bool:
    return isinstance(value, list) and all(isinstance(v, str) for v in value)


def _globs(value: Any, where: str, problems: list[str]) -> list[Glob]:
    if value is None:
        return []
    if not _strings(value):
        problems.append(f"{where} must be a list of strings")
        return []
    out = []
    for i, pattern in enumerate(value):
        try:
            out.append(compile_glob(pattern))
        except ValueError as exc:
            problems.append(f'{where}[{i}] "{pattern}" is not a valid pattern: {exc}')
    return out


def _text(raw: dict[str, Any], key: str, where: str, problems: list[str]) -> str:
    value = raw.get(key, "")
    if not isinstance(value, str):
        problems.append(f"{where}.{key} must be a string")
        return ""
    return value


def _node(raw: Any, i: int, problems: list[str]) -> ArchNode | None:
    where = f"nodes[{i}]"
    if not isinstance(raw, dict):
        problems.append(f"{where} must be an object")
        return None
    node_id = raw.get("id")
    if not isinstance(node_id, str) or not _ID.match(node_id):
        problems.append(f"{where}.id must be letters, digits, '_', '-' or '.'")
        return None
    if node_id == "unassigned" or node_id.startswith("ext."):
        problems.append(
            f'{where}.id "{node_id}" is lucille\' own (the Unassigned and outside parts)'
        )
        return None
    where = f'{where} ("{node_id}")'
    kind = raw.get("kind")
    if kind not in KINDS:
        problems.append(f"{where}.kind must be one of {', '.join(KINDS)}")
    parent = raw.get("parent")
    if parent is not None and not isinstance(parent, str):
        problems.append(f"{where}.parent must be a node id")
        parent = None
    tags = raw.get("tags", [])
    return ArchNode(
        node_id,
        _text(raw, "label", where, problems) or node_id,
        kind if kind in KINDS else "feature",
        parent,
        _text(raw, "summary", where, problems),
        _text(raw, "details", where, problems),
        _globs(raw.get("paths"), f"{where}.paths", problems),
        _globs(raw.get("exclude"), f"{where}.exclude", problems),
        tags if _strings(tags) else [],
    )


def _check_tree(nodes: list[ArchNode], problems: list[str]) -> None:
    ids = [n.id for n in nodes]
    seen: set[str] = set()
    for node_id in ids:
        if node_id in seen:
            problems.append(f'node id "{node_id}" is used twice')
        seen.add(node_id)
    by_id = {n.id: n for n in nodes}
    for node in nodes:
        if node.parent is not None and node.parent not in by_id:
            problems.append(f'node "{node.id}" has parent "{node.parent}", no node id')
            node.parent = None
    for node in nodes:
        chain, current = {node.id}, node.parent
        while current is not None:
            if current in chain:
                problems.append(f'node "{node.id}" is its own ancestor')
                node.parent = None
                break
            chain.add(current)
            current = by_id[current].parent


def _steps(
    raw: Any, where: str, keys: tuple[str, ...], problems: list[str]
) -> list[dict[str, str]]:
    if not isinstance(raw, list):
        problems.append(f"{where} must be a list")
        return []
    out = []
    for i, item in enumerate(raw):
        if not isinstance(item, dict) or not all(
            isinstance(item.get(k, ""), str) for k in keys
        ):
            problems.append(
                f"{where}[{i}] must be an object of strings ({', '.join(keys)})"
            )
            continue
        out.append({k: item.get(k, "") for k in keys})
    return out


def _flows(raw: Any, problems: list[str]) -> list[dict[str, Any]]:
    if not isinstance(raw, list):
        problems.append("flows must be a list")
        return []
    out = []
    for i, flow in enumerate(raw):
        where = f"flows[{i}]"
        if not isinstance(flow, dict) or not isinstance(flow.get("id"), str):
            problems.append(f"{where} needs an id and a title")
            continue
        steps = _steps(
            flow.get("steps", []), f"{where}.steps", ("node", "note"), problems
        )
        if len(steps) < 2:
            problems.append(f"{where}.steps needs at least 2 steps")
            continue
        out.append(
            {
                "id": flow["id"],
                "title": str(flow.get("title") or flow["id"]),
                "description": str(flow.get("description") or ""),
                "steps": steps,
            }
        )
    return out


def parse_architecture(raw: Any) -> Architecture:
    """Validate an ``architecture.json`` document; raises
    :class:`ArchitectureError` listing every problem."""
    problems: list[str] = []
    if not isinstance(raw, dict):
        raise ArchitectureError("architecture.json must be a JSON object")
    project = raw.get("project")
    if not isinstance(project, dict) or not isinstance(project.get("name"), str):
        problems.append("project must be an object with a name")
        project = {"name": "repository"}
    audience = raw.get("audience", "everyone")
    if audience not in AUDIENCES:
        problems.append(f"audience must be one of {', '.join(AUDIENCES)}")
        audience = "everyone"
    raw_nodes = raw.get("nodes")
    if not isinstance(raw_nodes, list) or not raw_nodes:
        problems.append("nodes must be a non-empty list")
        raw_nodes = []
    nodes = [n for i, r in enumerate(raw_nodes) if (n := _node(r, i, problems))]
    _check_tree(nodes, problems)
    edges = _steps(
        raw.get("edges", []), "edges", ("from", "to", "kind", "label"), problems
    )
    for i, edge in enumerate(edges):
        if edge["kind"] not in EDGE_KINDS:
            problems.append(f"edges[{i}].kind must be one of {', '.join(EDGE_KINDS)}")
    flows = _flows(raw.get("flows", []), problems)
    tour = _steps(raw.get("tour", []), "tour", ("node", "title", "note"), problems)
    if problems:
        raise ArchitectureError("\n".join(problems))
    summary = project.get("summary")
    return Architecture(
        {
            "name": project["name"],
            "summary": summary if isinstance(summary, str) else "",
        },
        audience,
        nodes,
        edges,
        flows,
        tour,
    )


def _read_json(path: Path) -> Any:
    try:
        return json.loads(path.read_text("utf-8-sig"))
    except ValueError as exc:
        raise ArchitectureError(f"{path.name} is not valid JSON: {exc}") from exc


def load_architecture(out: Path) -> Architecture | None:
    """``<out>/architecture.json``, validated; None when there is none."""
    path = out / "architecture.json"
    return parse_architecture(_read_json(path)) if path.is_file() else None


@dataclass
class Descriptions:
    """Names and descriptions by file path and by route key."""

    files: dict[str, dict[str, str]] = field(default_factory=dict)
    routes: dict[str, dict[str, str]] = field(default_factory=dict)


def _entries(raw: Any, where: str, problems: list[str]) -> dict[str, dict[str, str]]:
    if raw is None:
        return {}
    if not isinstance(raw, dict):
        problems.append(f"{where} must be an object")
        return {}
    out = {}
    for key, entry in raw.items():
        if not isinstance(entry, dict) or not all(
            isinstance(entry.get(k, ""), str) for k in ("name", "d")
        ):
            problems.append(f'{where}["{key}"] must be {{"name": "...", "d": "..."}}')
            continue
        if entry.get("d"):
            out[key] = {"name": entry.get("name", ""), "d": entry["d"]}
    return out


def load_descriptions(out: Path) -> Descriptions:
    """Every ``<out>/descriptions/*.json``, merged (later files win)."""
    found = Descriptions()
    problems: list[str] = []
    folder = out / "descriptions"
    for path in sorted(folder.glob("*.json")) if folder.is_dir() else []:
        raw = _read_json(path)
        if not isinstance(raw, dict):
            problems.append(f"descriptions/{path.name} must be a JSON object")
            continue
        found.files.update(_entries(raw.get("files"), f"{path.name} files", problems))
        found.routes.update(
            _entries(raw.get("routes"), f"{path.name} routes", problems)
        )
    if problems:
        raise ArchitectureError("\n".join(problems))
    return found


def assign_files(
    arch: Architecture, paths: list[str]
) -> tuple[dict[str, str], list[str]]:
    """Each path's owning node id (``unassigned`` when none claims it), and
    warnings: sibling ties, globs that match nothing."""
    matchers = [
        (n, arch.depth(n.id), arch.excludes(n.id)) for n in arch.nodes if n.paths
    ]
    hits: dict[tuple[str, str], int] = {}
    owner: dict[str, str] = {}
    ties: list[str] = []
    for path in paths:
        best: tuple[int, int] | None = None
        best_id, tie = "unassigned", False
        for node, depth, exclude in matchers:
            matched = [g for g in node.paths if g.regex.match(path)]
            if not matched or any(g.regex.match(path) for g in exclude):
                continue
            for g in matched:
                hits[(node.id, g.pattern)] = 1
            key = (depth, max(g.literal for g in matched))
            if best is None or key > best:
                best, best_id, tie = key, node.id, False
            elif key == best:
                tie = True
        owner[path] = best_id
        if tie:
            ties.append(path)
    warnings = [
        f'node "{n.id}" path "{g.pattern}" matches no file'
        for n, _, _ in matchers
        for g in n.paths
        if (n.id, g.pattern) not in hits
    ]
    if ties:
        warnings.append(
            f"{len(ties)} file(s) matched two sibling nodes equally; the first "
            f"declared won, e.g. {', '.join(ties[:3])}"
        )
    return owner, warnings
