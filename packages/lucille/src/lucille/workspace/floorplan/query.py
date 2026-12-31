"""Look things up in a map's ``graph.json``: ``overview``, ``find``,
``show`` and ``path``.

A port of floorplan's ``graph-query.js`` (the viewer keeps its own copy),
for the agent that answers the map's Ask bar (``lu floorplan query``),
for ``lu floorplan serve`` and for the MCP server. Item ids: ``n:<node
id>``, ``f:<member path>``, ``r:<transaction index>``, ``s:<path>#<n>``.
:func:`norm_id` also takes a bare path, a node id or ``TRAN <id>``.
"""

from __future__ import annotations

import json
import re
from collections import defaultdict, deque
from pathlib import Path
from typing import Any

from lucille.workspace.floorplan.impact import impact_of
from lucille.workspace.floorplan.scan_facts import RELATIONS

_FILLER = frozenset(
    "how does do did the a an is are where what which who of to for in on and "
    "or we i my our it work works happen happens get gets with".split()
)
_ROUTE = re.compile(r"^([A-Za-z]+)\s+(\S+)$")
_SYMBOL = re.compile(r"^s:(.*)#(\d+)$")
#: Results ``find`` returns, at most.
MAX_FIND = 40


#: What ``find``'s *kind* accepts: the pools, plus the item types ``find``
#: answers with ("function" is a symbol, "external" a part outside the
#: codebase), so a caller can filter on the type it just saw (#392).
KINDS = {
    "module": "module",
    "file": "file",
    "endpoint": "endpoint",
    "symbol": "symbol",
    "function": "symbol",
    "external": "external",
}


class QueryError(ValueError):
    """An unknown id, or a graph.json that cannot be read."""


def load_graph(path: Path) -> dict[str, Any]:
    """The graph in *path* (a ``graph.json`` or the map folder holding it)."""
    file = path / "graph.json" if path.is_dir() else path
    try:
        data = file.read_bytes()
    except OSError as exc:
        raise QueryError(f"cannot read {file}: {exc}") from exc
    return graph_from_bytes(data, file)


def _is_dict_list(value: object, required_str_key: str | None = None) -> bool:
    if not isinstance(value, list):
        return False
    for item in value:
        if not isinstance(item, dict):
            return False
        if required_str_key is not None and not isinstance(
            item.get(required_str_key), str
        ):
            return False
    return True


def _validate_graph(graph: object, file: Path) -> dict[str, Any]:
    if not isinstance(graph, dict):
        raise QueryError(f"{file} is not a floorplan graph")
    if "nodes" not in graph or not _is_dict_list(graph["nodes"], "id"):
        raise QueryError(
            f"{file} is not a floorplan graph: 'nodes' must be a list of objects"
        )
    files = graph.get("files")
    if "files" not in graph or not (
        _is_dict_list(files, "p") or (isinstance(files, dict) and not files)
    ):
        raise QueryError(
            f"{file} is not a floorplan graph: 'files' must be a list of objects"
        )
    if "project" in graph and not isinstance(graph["project"], dict):
        raise QueryError(
            f"{file} is not a floorplan graph: 'project' must be an object"
        )
    optional_keys: tuple[tuple[str, str | None], ...] = (
        ("edges", None),
        ("routes", "f"),
        ("links", None),
        ("flows", None),
    )
    for opt_key, opt_req in optional_keys:
        value = graph.get(opt_key)
        if value is not None and not _is_dict_list(value, opt_req):
            raise QueryError(
                f"{file} is not a floorplan graph: {opt_key!r} must be a list of objects"
            )
    return graph


def graph_from_bytes(data: bytes, file: Path) -> dict[str, Any]:
    """The graph in *data*, the bytes read from *file* (named in errors)."""
    try:
        graph = json.loads(data.decode("utf-8-sig"))
    except ValueError as exc:
        raise QueryError(f"cannot read {file}: {exc}") from exc
    return _validate_graph(graph, file)


def _names(*names: str) -> set[str]:
    """A member's names (its own and its file's), with and without an
    extension, upper case."""
    upper = {n.upper() for n in names if n}
    return upper | {n.rsplit(".", 1)[0] for n in upper}


class GraphQuery:
    """Queries over one graph, as floorplan's ``createGraphQuery``."""

    def __init__(self, graph: dict[str, Any]) -> None:
        self.g = graph
        self.nodes = {n["id"]: n for n in graph["nodes"]}
        self.files = {f["p"]: f for f in graph["files"]}
        self.routes: list[dict[str, Any]] = graph.get("routes") or []
        self.links: list[dict[str, Any]] = graph.get("links") or []
        self.routes_by_file: dict[str, list[int]] = defaultdict(list)
        for i, r in enumerate(self.routes):
            self.routes_by_file[r["f"]].append(i)
        self.kids: dict[str, list[str]] = defaultdict(list)
        for n in graph["nodes"]:
            if n.get("parent"):
                self.kids[n["parent"]].append(n["id"])

    # ---- ids ----

    def _chain(self, node_id: str) -> list[str]:
        out: list[str] = []
        node = self.nodes.get(node_id)
        while node is not None and node["id"] not in out:
            out.append(node["id"])
            node = self.nodes.get(node["parent"]) if node.get("parent") else None
        return out

    def _route(self, item: str) -> dict[str, Any] | None:
        try:
            index = int(item[2:])
        except ValueError:
            return None
        return self.routes[index] if 0 <= index < len(self.routes) else None

    def _symbol(self, item: str) -> tuple[dict[str, Any], list[Any]] | None:
        m = _SYMBOL.match(item)
        file = self.files.get(m.group(1)) if m else None
        symbols = (file or {}).get("s") or []
        if m is None or file is None or int(m.group(2)) >= len(symbols):
            return None
        return file, symbols[int(m.group(2))]

    def owners(self, item: str) -> list[str]:
        """The node ids *item* lives under, deepest first."""
        if item.startswith("n:"):
            return self._chain(item[2:])
        if item.startswith("f:"):
            file = self.files.get(item[2:])
            return self._chain(file["n"]) if file else []
        if item.startswith("r:"):
            route = self._route(item)
            return self.owners("f:" + route["f"]) if route else []
        if item.startswith("s:"):
            return self.owners("f:" + re.sub(r"#\d+$", "", item[2:]))
        return []

    def brief(self, item: str) -> dict[str, Any] | None:
        """``{id, type, name, description[, path]}`` for *item*, or None."""
        kind = item[:2]
        if kind == "n:" and item[2:] in self.nodes:
            n = self.nodes[item[2:]]
            typ = "external" if n.get("kind") == "external" else "module"
            return {
                "id": item,
                "type": typ,
                "name": n["label"],
                "description": n.get("summary") or "",
            }
        if kind == "f:" and item[2:] in self.files:
            f = self.files[item[2:]]
            return {
                "id": item,
                "type": "file",
                "name": f["name"],
                "description": f.get("d") or "",
                "path": f["p"],
            }
        return self._brief_other(item)

    def _brief_other(self, item: str) -> dict[str, Any] | None:
        if item.startswith("r:"):
            r = self._route(item)
            return r and {
                "id": item,
                "type": "endpoint",
                "name": r["name"],
                "description": r.get("d") or "",
                "path": f"{r['m']} {r['p']}",
            }
        found = self._symbol(item) if item.startswith("s:") else None
        if found is None:
            return None
        file, s = found
        return {
            "id": item,
            "type": s[1],
            "name": s[0],
            "description": s[4] if len(s) > 4 else "",
            "path": f"{file['p']}:{s[2]}",
        }

    def exists(self, item: str) -> bool:
        return self.brief(item) is not None

    def norm_id(self, item: str) -> str:
        """An id from what people pass: an id, a path, a node id or
        ``TRAN <id>``."""
        item = str(item or "").strip().replace("\\", "/")
        item = item.removeprefix("./")
        if self.exists(item):
            return item
        if item in self.files:
            return "f:" + item
        if item in self.nodes:
            return "n:" + item
        m = _ROUTE.match(item)
        if m:
            method, path = m.group(1).upper(), m.group(2)
            for i, r in enumerate(self.routes):
                if r["m"] == method and r["p"].upper() == path.upper():
                    return f"r:{i}"
        return self._named(item) or item

    def _named(self, item: str) -> str | None:
        """The file id of a member named *item* (``CBTRN02C``,
        ``CBTRN02C.cbl``), as ``impact`` and ``crud`` take names."""
        found = self.members_named(item)
        # two members of one name: the caller must give the path
        return "f:" + found[0] if len(found) == 1 else None

    def members_named(self, item: str) -> list[str]:
        """The paths of the members named *item* (``CBTRN02C``,
        ``CBTRN02C.cbl``)."""
        wanted = item.upper()
        return sorted(
            path
            for path, file in self.files.items()
            if wanted in _names(str(file.get("name") or ""), path.rsplit("/", 1)[-1])
        )

    def _member_name(self, text: str) -> str:
        """*text* for ``impact`` / ``crud``: a transaction (``r:<n>`` or
        ``GET /X``) becomes its program's file id; anything else is passed
        on as typed, since both take paths, ``f:`` ids, names and stores."""
        item = self.norm_id(text)
        if item.startswith("r:"):
            route = self._route(item)
            if route and route.get("f"):
                return "f:" + str(route["f"])
        return text

    def _inside(self, x: str, container: str) -> bool:
        if x == container:
            return True
        if container.startswith("n:"):
            return container[2:] in self.owners(x)
        if not container.startswith("f:"):
            return False
        if x.startswith("r:"):
            route = self._route(x)
            return route is not None and "f:" + route["f"] == container
        if x.startswith("s:"):
            return "f:" + re.sub(r"#\d+$", "", x[2:]) == container
        return False

    def _owner_item(self, end: str) -> str:
        if end.startswith("f:"):
            return "n:" + str((self.files.get(end[2:]) or {}).get("n", ""))
        return end

    # ---- find ----

    @staticmethod
    def find_kind(kind: str | None) -> str | None:
        """*kind* as the pools name it, in any case; unset or blank is none.
        Anything outside :data:`KINDS` is a :class:`QueryError`, never an
        empty answer."""
        if kind is None or not kind.strip():
            return None
        try:
            return KINDS[kind.strip().lower()]
        except KeyError:
            raise QueryError(f"unknown kind {kind!r}: use {', '.join(KINDS)}") from None

    def _pool(self, kind: str | None) -> list[tuple[str, str, str, str, int]]:
        pool: list[tuple[str, str, str, str, int]] = []
        if kind in (None, "module", "external"):
            pool += [
                ("n:" + n["id"], n["label"], n.get("summary") or "", n["id"], 4)
                for n in self.g["nodes"]
                if kind is None or (n.get("kind") == "external") == (kind == "external")
            ]
        if kind in (None, "file"):
            pool += [
                ("f:" + f["p"], f["name"], f.get("d") or "", f["p"], 3)
                for f in self.g["files"]
            ]
        if kind in (None, "endpoint"):
            pool += [
                (f"r:{i}", r["name"], r.get("d") or "", f"{r['m']} {r['p']}", 3)
                for i, r in enumerate(self.routes)
            ]
        if kind in (None, "symbol"):
            for f in self.g["files"]:
                pool += [
                    (f"s:{f['p']}#{i}", s[0], s[4] if len(s) > 4 else "", f["p"], 1)
                    for i, s in enumerate(f.get("s") or [])
                ]
        return pool

    @staticmethod
    def _term_score(term: str, name: str, path: str, desc: str) -> int:
        if name == term:
            return 30
        if name.startswith(term):
            return 20
        if term in name:
            return 12
        if term in path:
            return 7
        return 5 if term in desc else 0

    def find(
        self, query: str, kind: str | None = None, limit: int | None = 15
    ) -> list[dict[str, Any]]:
        """Items matching every word of *query* (or, when none does, the
        best partial matches), best first. *kind* is one of :data:`KINDS`."""
        kind = self.find_kind(kind)
        words = str(query or "").lower().split()
        terms = [w for w in words if w not in _FILLER] or words
        if not terms:
            return []
        scored: list[tuple[int, float, str]] = []
        for item, name, desc, path, weight in self._pool(kind):
            n, d, p = name.lower(), desc.lower(), path.lower()
            scores = [self._term_score(t, n, p, d) for t in terms]
            hits = sum(1 for s in scores if s)
            if hits:
                scored.append((hits, sum(scores) + weight * 2 - len(n) * 0.02, item))
        best = max((s[0] for s in scored), default=0)
        floor = best if best == len(terms) else max(1, -(-len(terms) // 2))
        ranked = sorted(
            (s for s in scored if s[0] >= floor), key=lambda s: (-s[0], -s[1])
        )
        cap = max(1, min(int(15 if limit is None else limit), MAX_FIND))
        return [b for _, _, item in ranked[:cap] if (b := self.brief(item))]

    # ---- show ----

    def connections(self, item: str, most: int = 15) -> dict[str, Any]:
        """What *item* depends on and what uses it, heaviest first."""
        out: dict[str, dict[str, Any]] = {}
        into: dict[str, dict[str, Any]] = {}
        for link in self.links:
            ia, ib = self._inside(link["a"], item), self._inside(link["b"], item)
            if ia == ib:
                continue
            other = link["b"] if ia else link["a"]
            if item.startswith("n:"):
                other = self._owner_item(other)
            side = out if ia else into
            cur = side.setdefault(
                f"{other}|{link['k']}", {"id": other, "via": link["k"], "weight": 0}
            )
            cur["weight"] += link.get("w", 1)

        def fmt(side: dict[str, dict[str, Any]]) -> list[dict[str, Any]]:
            rows = sorted(side.values(), key=lambda c: -c["weight"])[:most]
            return [
                {**b, "via": c["via"], "weight": c["weight"]}
                for c in rows
                if (b := self.brief(c["id"]))
            ]

        return {"dependsOn": fmt(out), "usedBy": fmt(into)}

    def show(self, item: str) -> dict[str, Any]:
        """One item: its description, where it sits, and its connections."""
        item = self.norm_id(item)
        b = self.brief(item)
        if b is None:
            shared = self.members_named(item)
            if len(shared) > 1:
                raise QueryError(
                    f'More than one member is named "{item}": '
                    + ", ".join(f"f:{p}" for p in shared)
                    + "; show one by its id."
                )
            raise QueryError(
                f'Unknown id "{item}". Use find first; ids look like '
                "n:programs, f:cbl/ORDMAIN.cbl, r:0 or TRAN ORD1."
            )
        res: dict[str, Any] = dict(b)
        owners = self.owners(item)
        at = 1 if item.startswith("n:") else 0
        parent = owners[at] if len(owners) > at else None
        if parent:
            res["partOf"] = {"id": "n:" + parent, "name": self.nodes[parent]["label"]}
        recent = self.g.get("recent") or {}
        notes = [x for x in recent.get("items") or [] if x.get("id") == item]
        if notes:
            tasks = recent.get("tasks") or []
            res["recentWork"] = [
                f"{tasks[x['task']]['title'] if x['task'] < len(tasks) else ''}: "
                f"{x.get('note', '')}"
                for x in notes
            ]
        if item.startswith("n:"):
            self._show_node(item, res)
        elif item.startswith("f:"):
            self._show_file(item, res)
        elif item.startswith("r:"):
            self._show_route(item, res)
        else:
            self._show_symbol(item, res)
        return res

    def _show_node(self, item: str, res: dict[str, Any]) -> None:
        n = self.nodes[item[2:]]
        if n.get("details"):
            res["details"] = n["details"]
        stats = n.get("stats") or {}
        res["size"] = {"files": stats.get("files", 0), "loc": stats.get("loc", 0)}
        res["children"] = [
            {
                "id": "n:" + k,
                "name": self.nodes[k]["label"],
                "description": self.nodes[k].get("summary") or "",
            }
            for k in self.kids.get(n["id"], [])
        ]
        inside = [f for f in self.g["files"] if n["id"] in self.owners("f:" + f["p"])]
        inside.sort(key=lambda f: -f.get("loc", 0))
        res["files"] = [
            {"id": "f:" + f["p"], "name": f["name"], "description": f.get("d") or ""}
            for f in inside[:12]
        ]
        if len(inside) > 12:
            res["moreFiles"] = len(inside) - 12
        res["endpoints"] = sum(
            1 for r in self.routes if n["id"] in self.owners("f:" + r["f"])
        )
        res.update(self.connections(item))

    def _show_file(self, item: str, res: dict[str, Any]) -> None:
        f = self.files[item[2:]]
        node = self.nodes.get(f["n"]) or {}
        res.update(
            {
                "loc": f.get("loc", 0),
                "module": {"id": "n:" + f["n"], "name": node.get("label")},
            }
        )
        if f.get("note"):
            res["note"] = f["note"]
        routes = self.routes_by_file.get(f["p"], [])
        if routes:
            res["endpoints"] = [
                {
                    "id": f"r:{i}",
                    "method": self.routes[i]["m"],
                    "path": self.routes[i]["p"],
                    "name": self.routes[i]["name"],
                }
                for i in routes[:40]
            ]
        symbols = f.get("s") or []
        if symbols:
            res["exports"] = [
                f"s:{f['p']}#{i} {s[0]} ({s[1]})" for i, s in enumerate(symbols[:30])
            ]
        res.update(self.connections(item, 20))

    def _show_route(self, item: str, res: dict[str, Any]) -> None:
        r = self.routes[int(item[2:])]
        res.update(
            {
                "method": r["m"],
                "routePath": r["p"],
                "handler": r.get("h"),
                "line": r.get("l"),
                "file": {
                    "id": "f:" + r["f"],
                    "name": (self.files.get(r["f"]) or {}).get("name"),
                },
            }
        )

    def _show_symbol(self, item: str, res: dict[str, Any]) -> None:
        found = self._symbol(item)
        if found is None:
            return
        file, _ = found
        res["file"] = {"id": "f:" + file["p"], "name": file["name"]}

    # ---- path ----

    def path(self, start: str, goal: str) -> dict[str, Any]:
        """The shortest chain of calls, copies and data links from anything
        inside *start* to anything inside *goal*."""
        start, goal = self.norm_id(start), self.norm_id(goal)
        if not self.exists(start) or not self.exists(goal):
            raise QueryError("Unknown id; use find first.")
        # a transaction has no links of its own: its program has them
        start, goal = self._file_of(start), self._file_of(goal)
        adj: dict[str, list[tuple[str, dict[str, Any]]]] = defaultdict(list)
        ends: dict[str, None] = {}
        for link in self.links:
            adj[link["a"]].append((link["b"], link))
            ends[link["a"]] = ends[link["b"]] = None
        starts = [x for x in ends if self._inside(x, start)]
        prev: dict[str, tuple[str, dict[str, Any]] | None] = dict.fromkeys(starts)
        queue = deque(starts)
        found = self._bfs(queue, adj, prev, goal)
        if found is None:
            return {
                "found": False,
                "note": f"No chain of calls, copies or data leads from {start} to "
                f"{goal}. Try the reverse direction, or the two may only meet "
                "through something they share.",
            }
        hops: list[dict[str, Any]] = []
        x = found
        while (step := prev.get(x)) is not None:
            before, link = step
            hops.insert(
                0, {"from": self.brief(before), "to": self.brief(x), "via": link["k"]}
            )
            x = before
        return {"found": True, "hops": hops[:15]}

    def _file_of(self, item: str) -> str:
        route = self._route(item) if item.startswith("r:") else None
        return "f:" + route["f"] if route else item

    def _bfs(
        self,
        queue: deque[str],
        adj: dict[str, list[tuple[str, dict[str, Any]]]],
        prev: dict[str, tuple[str, dict[str, Any]] | None],
        goal: str,
    ) -> str | None:
        while queue:
            x = queue.popleft()
            for y, link in adj.get(x, []):
                if y in prev:
                    continue
                prev[y] = (x, link)
                if self._inside(y, goal):
                    return y
                queue.append(y)
        return None

    # ---- overview ----

    def overview(self) -> dict[str, Any]:
        """The project, its top-level parts, flows and counts."""
        g = self.g
        raw_project = g.get("project")
        project: dict[str, Any] = raw_project if isinstance(raw_project, dict) else {}
        res: dict[str, Any] = {
            "project": project.get("name") or "",
            "summary": project.get("summary") or "",
            "systems": [
                {
                    "id": "n:" + n["id"],
                    "name": n["label"],
                    "kind": n.get("kind"),
                    "description": n.get("summary") or "",
                    "modules": [
                        f"n:{k} {self.nodes[k]['label']}"
                        for k in self.kids.get(n["id"], [])
                    ],
                }
                for n in g["nodes"]
                if not n.get("parent")
            ],
            "flows": [
                {
                    "title": f["title"],
                    "steps": [f"{s['ref']} {s['note']}" for s in f["steps"]],
                }
                for f in g.get("flows") or []
            ],
            "counts": {"files": len(g["files"]), "endpoints": len(self.routes)},
        }
        recent = g.get("recent")
        if recent:
            res["recentWork"] = [
                {
                    "title": t.get("title"),
                    "request": t.get("request"),
                    "summary": t.get("summary"),
                    "changed": [
                        f"{x['id']} {x.get('note', '')}"
                        for x in recent.get("items") or []
                        if x.get("task") == i
                    ],
                }
                for i, t in enumerate(recent.get("tasks") or [])
            ]
        return res

    def run(
        self,
        command: str,
        args: list[str],
        kind: str | None = None,
        limit: int | None = None,
    ) -> Any:
        """One query by name, as ``lu floorplan query`` and the MCP tool
        take it."""
        if command == "overview":
            return self.overview()
        if command == "find":
            return self.find(" ".join(args), kind, limit)
        if command == "show" and len(args) >= 1:
            return self.show(args[0])
        if command == "path" and len(args) >= 2:
            return self.path(args[0], args[1])
        if command == "impact" and args:
            return _found(impact_of(self.g, self._member_name(" ".join(args))))
        if command == "crud" and args:
            # crud.py reads the JCL parser; importing query must not load it
            from lucille.workspace.floorplan.crud import crud_of

            return _found(crud_of(self.g, self._member_name(" ".join(args))))
        if command == "lineage" and args:
            from lucille.workspace.floorplan.lineage import lineage_of

            return _found(lineage_of(self.g, " ".join(args)))
        raise QueryError(
            'commands: overview | find "<words>" [--kind module|file|endpoint|symbol|external] '
            "| show <id> | path <fromId> <toId> | impact <id or name> | crud <id or name>"
            " | lineage <store>"
        )


def _found(result: dict[str, Any]) -> dict[str, Any]:
    """*result*, or a :class:`QueryError` (exit status 1) for a lookup that
    found nothing."""
    if "error" in result:
        raise QueryError(str(result["error"]))
    return result


#: What an answer looks like (floorplan's schema; the viewer reads it).
ANSWER_SCHEMA: dict[str, Any] = {
    "type": "object",
    "properties": {
        "title": {
            "type": "string",
            "description": "Short title for the answer view, at most 6 words.",
        },
        "answer": {
            "type": "string",
            "description": "The answer in Markdown, at most ~180 words. Mention map items inline as [[id]].",
        },
        "items": {
            "type": "array",
            "description": "3-14 map items most relevant to the answer, most important first.",
            "items": {
                "type": "object",
                "properties": {
                    "id": {"type": "string"},
                    "note": {
                        "type": "string",
                        "description": "Why this item matters here, at most 15 words.",
                    },
                },
                "required": ["id", "note"],
            },
        },
        "steps": {
            "type": "array",
            "description": "Optional ordered walkthrough when the answer is a sequence (a job's steps, a transaction's calls). Empty otherwise.",
            "items": {
                "type": "object",
                "properties": {"id": {"type": "string"}, "note": {"type": "string"}},
                "required": ["id", "note"],
            },
        },
        "followups": {
            "type": "array",
            "description": "2-3 short follow-up questions the person might ask next.",
            "items": {"type": "string"},
        },
        "facts": {
            "type": "array",
            "description": "Every relationship the answer states between two "
            "names (programs, jobs, transactions, files, datasets, tables, "
            "copybooks); the map checks each against the scan.",
            "items": {
                "type": "object",
                "properties": {
                    "subject": {"type": "string"},
                    "relation": {"type": "string", "enum": list(RELATIONS)},
                    "object": {"type": "string"},
                },
                "required": ["subject", "relation", "object"],
            },
        },
    },
    "required": ["title", "answer", "items"],
}

#: A requested flow: an ordered walkthrough of map items.
FLOW_SCHEMA: dict[str, Any] = {
    "type": "object",
    "properties": {
        "title": {
            "type": "string",
            "description": "Short flow title, at most 6 words.",
        },
        "description": {
            "type": "string",
            "description": "One sentence on what the flow shows.",
        },
        "steps": {
            "type": "array",
            "description": "3-9 steps in the order things happen, each a map item and what happens there.",
            "items": {
                "type": "object",
                "properties": {
                    "id": {"type": "string"},
                    "note": {
                        "type": "string",
                        "description": "What happens at this step, at most 18 words.",
                    },
                },
                "required": ["id", "note"],
            },
        },
    },
    "required": ["title", "steps"],
}


def _lookups(command: str) -> str:
    return (
        f'Query the map from the shell: `{command} overview`, `{command} find "<words>" '
        f"[--kind module|file|endpoint|symbol|external]`, `{command} show <id>`, "
        f"`{command} path <fromId> <toId>`, and `{command} facts <NAME>...`: what "
        "the scan database says about a program, job, transaction, file, dataset "
        "or table (who writes, reads, uses, calls, copies or runs it, and what it "
        "does, each with member and line). Every result is JSON with ids."
    )


def _scan_rules(facts: str) -> list[str]:
    """How to answer from the scan, with the facts already looked up."""
    rules = [
        "The scan database is the authority on who writes, reads, calls, copies "
        "or runs what. Base every list of programs, jobs, files or datasets on "
        "it (the facts below, or the facts command): never on a grep alone. "
        "Read or grep the members only for what the scan does not hold (what a "
        "paragraph does, the exact statement line), and say so when you do.",
        "When the scan has no row for something, write that it is not in the "
        "scan; do not guess. Name the member and line of each fact you use.",
    ]
    if facts:
        rules.append(
            "What the scan says about the names in the question (complete for "
            "what the scan sees):\n" + facts
        )
    return rules


_IDS = (
    "Only use ids that the map or the facts gave you, exactly as given (a "
    "transaction is r:<number>, never r:<name>). Do not change any file."
)


#: Who asks, per map mode (``modes.py``): how the answer is worded.
READERS = {
    "analyst": "The reader is a business analyst: answer in plain business words "
    "(what people do, the rules, the data), give member names only in brackets "
    "after the plain name, and leave out line numbers and code.",
    "developer": "The reader is a developer: name the members, paragraphs, "
    "copybooks and lines, and say exactly where in the code each thing happens.",
    "architect": "The reader is an architect: answer at the level of areas, "
    "online versus batch, shared datasets and tables, schedules and interfaces; "
    "name single programs only where they matter.",
}


def ask_instructions(
    graph: dict[str, Any], command: str, facts: str = "", audience: str = ""
) -> str:
    """The system prompt for a question asked from the map; *command* runs
    ``lu floorplan query`` on this map; *facts* is what the scan says
    about the names the question spells; *audience* is the map's mode,
    which sets the wording (:data:`READERS`)."""
    return "\n".join(
        [
            f'You answer questions about the mainframe codebase "{graph["project"]["name"]}" '
            "for someone exploring an interactive map of it.",
            "The map has cards for parts (ids n:...), members: programs, copybooks, "
            "jobs, BMS maps and definitions (f:<path>), CICS transactions "
            "(r:<number>), connected by calls, copies, job steps and the tables, "
            "datasets and IMS segments they share.",
            _lookups(command),
            *_scan_rules(facts),
            "Use a few lookups, not dozens. Then reply with JSON only: "
            '{"title", "answer", "items", "steps", "followups", "facts"}.',
            "- answer: Markdown, at most ~180 words, plain and specific. Refer to map "
            "items inline as [[id]] (they become clickable).",
            "- items: the 3-14 cards that best show the answer, most important first, "
            "each with a note (at most 15 words) on its role.",
            "- steps: an ordered walkthrough when the answer is a sequence (a job's "
            "steps, a transaction's calls); otherwise [].",
            "- followups: 2-3 short follow-up questions.",
            "- facts: each relationship the answer states, as {subject, relation "
            f"({' | '.join(RELATIONS)}), object}} with plain names (COACTUPC, "
            "ACCTDAT, POSTTRAN), for the map to check against the scan.",
            _IDS,
            *([READERS[audience]] if audience in READERS else []),
        ]
    )


def flow_instructions(graph: dict[str, Any], command: str, facts: str = "") -> str:
    """The system prompt for a flow requested from the map."""
    return "\n".join(
        [
            "You build guided flows for an interactive map of the mainframe codebase "
            f'"{graph["project"]["name"]}". A flow is an ordered walkthrough: each '
            "step is one map item (part n:..., member f:..., transaction r:...) and a "
            "note on what happens there.",
            _lookups(command),
            *_scan_rules(facts),
            "Trace what the person asks for from its trigger (a transaction, a job "
            "or its schedule) to its final effect (a table or dataset written, a "
            "screen sent, a report).",
            "Use 3-9 steps. Prefer the most specific item (a member over its part), "
            "and make consecutive steps things that really call, run or feed each "
            "other.",
            'Reply with JSON only: {"title", "description", "steps": [{"id", "note"}]}.',
            _IDS,
        ]
    )
