"""What a change to one member or store may reach, from the map's graph:
the impact view of the served and static map (``ui/96-impact.js`` does
the same walk in the browser) and ``lu floorplan query <map> impact``.

- A copybook: every member that copies it, through nested copybooks; the
  programs among them are changed with it.
- A program (or the programs a copybook change reaches): the programs that
  call or ``EXEC CICS LINK`` to them, directly or through other programs (an
  ``XCTL`` hands control to another screen and runs none of its code, so it
  is not followed); the jobs and PROCs whose
  steps run any of those (and the jobs that run those PROCs); the
  transactions that start any of those.
- For a program or job: the data it creates, updates or deletes
  (``graph.crud``), and who reads that data next: a program or job outside
  the changed set that reads one of those stores. Not for a copybook: which
  of its copiers' files it lays out is not known.
- A dataset, table or IMS segment: the programs and jobs that change it and
  those that read it (``graph.crud``), then the programs that call those,
  the jobs that run them and the transactions that start them.

Only what the map knows: dynamic calls the scan could not resolve and
programs outside the checkout are not followed.
"""

from __future__ import annotations

from collections import defaultdict
from typing import Any

#: Items one group lists, at most (``total`` keeps the full count).
MAX_ITEMS = 200

_MEMBER_KINDS = ("program", "copybook", "bms", "job", "proc")
#: Kinds a program copies in (a BMS map: its symbolic map), so a change
#: reaches every program that copies it.
_COPIED_KINDS = ("copybook", "bms")

_GROUPS = (
    ("copied_by", "Copy it"),
    ("readers_store", "Read it"),
    ("writers_store", "Change it"),
    ("callers", "Call it, directly or through other programs"),
    ("jobs", "Jobs that run it"),
    ("transactions", "Transactions that start it"),
    ("changes", "Data it creates, updates or deletes"),
    ("read_next", "Read that data next"),
)


def _moves_only(graph: dict[str, Any]) -> set[tuple[str, str]]:
    """(program, program) pairs where every call is an ``EXEC CICS XCTL``:
    control passes to the other screen, whose code the first never runs."""
    kinds: dict[tuple[str, str], set[str]] = defaultdict(set)
    for path, facts in (graph.get("code") or {}).items():
        for call in facts.get("calls", []):
            if len(call) > 2 and call[2]:
                command = str(call[3]).upper() if len(call) > 3 else ""
                kinds[(path, call[2])].add(command)
    return {pair for pair, found in kinds.items() if found == {"XCTL"}}


class _Index:
    def __init__(self, graph: dict[str, Any]) -> None:
        self.graph = graph
        self.files = {f["p"]: f for f in graph.get("files", [])}
        self.callers: dict[str, set[str]] = defaultdict(set)
        self.callees: dict[str, set[str]] = defaultdict(set)
        self.includers: dict[str, set[str]] = defaultdict(set)
        moves = _moves_only(graph)
        for link in graph.get("links", []):
            a, b = link["a"], link["b"]
            if not (a.startswith("f:") and b.startswith("f:")) or a == b:
                continue
            if link["k"] == "call" and (a[2:], b[2:]) not in moves:
                self.callers[b[2:]].add(a[2:])
                self.callees[a[2:]].add(b[2:])
            elif link["k"] == "import" and self.kind(b[2:]) == "proc":
                # `EXEC PROC=P` (an import link): the job runs the PROC
                self.callers[b[2:]].add(a[2:])
                self.callees[a[2:]].add(b[2:])
            elif link["k"] == "import":
                self.includers[b[2:]].add(a[2:])
        crud = graph.get("crud") or {}
        self.stores = crud.get("stores", [])
        self.members = crud.get("members", [])
        self.changes: dict[str, set[int]] = defaultdict(set)  # member -> stores
        self.writers: dict[int, set[str]] = defaultdict(set)
        self.readers: dict[int, set[str]] = defaultdict(set)
        self._index_cells(crud.get("cells", []))

    def _index_cells(self, cells: list[list[Any]]) -> None:
        # the generations of one GDG are one data set for who writes and
        # who reads it next: a job writing BASE(+1) feeds one reading BASE(0)
        same: dict[str, list[int]] = defaultdict(list)
        for i, store in enumerate(self.stores):
            if store.get("gdg_base"):
                same[str(store["gdg_base"])].append(i)
        siblings = {i: group for group in same.values() for i in group}
        for m, s, letters, *_ in cells:
            path = self.members[m]["ref"][2:]
            writes = bool(set(letters) & set("CUD"))
            if writes:
                self.changes[path].add(s)
            for t in siblings.get(s, [s]):
                if writes:
                    self.writers[t].add(path)
                if "R" in letters:
                    self.readers[t].add(path)

    def kind(self, path: str) -> str:
        return str(self.files.get(path, {}).get("kind", ""))

    def closure(self, start: set[str], up: dict[str, set[str]]) -> set[str]:
        seen: set[str] = set()
        todo = list(start)
        while todo:
            for nxt in up.get(todo.pop(), ()):
                if nxt not in seen and nxt not in start:
                    seen.add(nxt)
                    todo.append(nxt)
        return seen

    def store_index(self, item: str) -> int | None:
        """A store by ``s:<index>``, by name, or by its card id when no other
        store shares that card (several tables one DDL member defines);
        -1 when several stores have that name (a dataset and a table)."""
        wanted = item.strip()
        if wanted.startswith("s:") and wanted[2:].isascii() and wanted[2:].isdigit():
            n = int(wanted[2:])
            return n if n < len(self.stores) else None
        named = [
            i for i, s in enumerate(self.stores) if wanted.upper() == s["name"].upper()
        ]
        if named:
            return named[0] if len(named) == 1 else -1
        by_ref = [
            i for i, s in enumerate(self.stores) if s["ref"] and s["ref"] == wanted
        ]
        return by_ref[0] if len(by_ref) == 1 else None

    def stores_of_card(self, item: str) -> list[int]:
        """The stores whose card id is *item*, when several share it (the
        segments of one DBD, the tables of one DDL member)."""
        wanted = item.strip()
        found = [
            i for i, s in enumerate(self.stores) if s["ref"] and s["ref"] == wanted
        ]
        return found if len(found) > 1 else []

    def route_program(self, item: str) -> str | None:
        """The program of the one transaction whose id is *item* (with or
        without ``TRAN``), when it is on the map."""
        wanted = item.strip().upper().removeprefix("TRAN ").strip()
        found = {
            str(r.get("f"))
            for r in self.graph.get("routes", [])
            if str(r.get("p", "")).upper() == wanted and r.get("f") in self.files
        }
        return found.pop() if len(found) == 1 else None

    def path_of(self, item: str) -> str | None:
        wanted = item.strip().replace("\\", "/").removeprefix("f:")
        if wanted in self.files:
            return wanted
        named = self.named(wanted)
        return named[0] if len(named) == 1 else None

    def named(self, name: str) -> list[str]:
        """The paths of every member called *name*."""
        return sorted(
            p
            for p, f in self.files.items()
            if f.get("name", "").upper() == name.upper()
        )


def _programs_reached(ix: _Index, path: str) -> tuple[set[str], set[str]]:
    """(the members that copy *path*, the programs changed with it)."""
    if ix.kind(path) in _COPIED_KINDS:
        copied = ix.closure({path}, ix.includers)
        return copied, {p for p in copied if ix.kind(p) == "program"}
    return set(), {path} if ix.kind(path) == "program" else set()


def _run_by(ix: _Index, programs: set[str], members: set[str]) -> set[str]:
    """The jobs and PROCs that run *programs*, and the jobs that run those PROCs
    or the PROCs among *members* (a PROC that changes the data itself)."""
    direct = {
        a
        for p in programs
        for a in ix.callers.get(p, ())
        if ix.kind(a) in ("job", "proc")
    }
    procs = {p for p in direct | members if ix.kind(p) == "proc"}
    return direct | {
        j for j in ix.closure(procs, ix.callers) if ix.kind(j) in ("job", "proc")
    }


def _transactions(ix: _Index, programs: set[str]) -> list[str]:
    return [
        f"r:{i}"
        for i, r in enumerate(ix.graph.get("routes", []))
        if r.get("f") in programs
    ]


def _item(ix: _Index, ref: str, note: str = "") -> dict[str, str]:
    if ref.startswith("r:"):
        route = ix.graph["routes"][int(ref[2:])]
        name = f"{route.get('m', 'TRAN')} {route.get('p', '')}".strip()
    elif ref.startswith("f:"):
        name = str(ix.files.get(ref[2:], {}).get("name", ref[2:]))
        note = note or ix.kind(ref[2:])
    else:
        name = ref
    return {"ref": ref, "name": name, "note": note}


def _store_item(ix: _Index, s: int) -> dict[str, str]:
    store = ix.stores[s]
    return {"ref": store["ref"], "name": store["name"], "note": store["kind"]}


def _group(key: str, items: list[dict[str, str]]) -> dict[str, Any]:
    label = dict(_GROUPS)[key]
    items = sorted(items, key=lambda x: (x["name"], x["ref"]))
    return {"key": key, "label": label, "total": len(items), "items": items[:MAX_ITEMS]}


def impact_of(graph: dict[str, Any], item: str) -> dict[str, Any]:
    """What a change to *item* (a member path or ``f:`` id or unique name,
    a store's name, ``s:<index>`` or card id) may reach. ``{"error": ...}``
    when the map has no such member or store, or several stores that name."""
    if not item.strip():
        return {"error": "name a member or store on the map"}
    ix = _Index(graph)
    path = ix.path_of(item)
    store = ix.store_index(item)
    card = f"f:{path}"  # the path as resolved: f:ims\\X.dbd is f:ims/X.dbd
    several = ix.stores_of_card(card) if path is not None else []
    if path is not None and ix.kind(path) not in _MEMBER_KINDS and several:
        # a DBD holding several segments (a DDL member several tables):
        # what reaches any of them
        return _stores_impact(ix, several, path)
    if path is not None and (store is None or ix.kind(path) in _MEMBER_KINDS):
        store = None  # a member's path wins over a store defined in it
    else:
        path = None
    if store == -1:
        return {"error": f"more than one store named {item!r}: use s:<index>"}
    if path is None and store is None:
        # a bare transaction id (CAUP): its program, as ``TRAN CAUP`` gives
        path = ix.route_program(item)
    if path is None and store is None:
        shared = ix.named(item.strip().removeprefix("f:"))
        if len(shared) > 1:
            listed = ", ".join(f"f:{p} ({ix.kind(p)})" for p in shared)
            return {
                "error": f"more than one member named {item!r}: {listed}; name "
                "one by its id"
            }
        return {"error": f"no member or store named {item!r} on the map"}
    groups: dict[str, list[dict[str, str]]] = {}
    if path is not None:
        copied, changed = _programs_reached(ix, path)
        groups["copied_by"] = [_item(ix, "f:" + p) for p in copied]
        target = {
            "ref": "f:" + path,
            "name": ix.files[path].get("name", path),
            "kind": ix.kind(path),
        }
        if ix.kind(path) in ("job", "proc"):
            changed_members = {path}
        else:
            changed_members = changed
    else:
        assert store is not None
        s = ix.stores[store]
        target = {"ref": s["ref"], "name": s["name"], "kind": s["kind"]}
        changed, changed_members = _store_users(ix, [store], groups)
    return _finish(ix, groups, target, path, changed, changed_members)


def _store_users(
    ix: _Index, stores: list[int], groups: dict[str, list[dict[str, str]]]
) -> tuple[set[str], set[str]]:
    """Fill the writers and readers of *stores* into *groups*; the programs
    and the jobs or PROCs among them."""
    writers: set[str] = set().union(*(ix.writers.get(s, set()) for s in stores))
    readers: set[str] = set().union(*(ix.readers.get(s, set()) for s in stores))
    groups["writers_store"] = [_item(ix, "f:" + p) for p in writers]
    groups["readers_store"] = [_item(ix, "f:" + p) for p in readers - writers]
    changed = {p for p in writers | readers if ix.kind(p) == "program"}
    members = {p for p in writers | readers if ix.kind(p) in ("job", "proc")}
    return changed, members


def _stores_impact(ix: _Index, stores: list[int], path: str) -> dict[str, Any]:
    groups: dict[str, list[dict[str, str]]] = {}
    target = {
        "ref": "f:" + path,
        "name": ix.files[path].get("name", path),
        "kind": ix.kind(path),
    }
    changed, members = _store_users(ix, stores, groups)
    return _finish(ix, groups, target, None, changed, members)


def _finish(
    ix: _Index,
    groups: dict[str, list[dict[str, str]]],
    target: dict[str, str],
    path: str | None,
    changed: set[str],
    changed_members: set[str],
) -> dict[str, Any]:
    callers = {p for p in ix.closure(changed, ix.callers) if ix.kind(p) == "program"}
    programs = changed | callers
    groups["callers"] = [_item(ix, "f:" + p) for p in callers]
    groups["jobs"] = [
        _item(ix, "f:" + p)
        for p in _run_by(ix, programs, changed_members) - changed_members
    ]
    groups["transactions"] = [_item(ix, r) for r in _transactions(ix, programs)]
    if path is not None and ix.kind(path) not in _COPIED_KINDS:
        # a copybook's own data is not known: its copiers write many files
        # a job or PROC changes what the programs its steps run change
        runs = {
            p
            for p in ix.closure({path}, ix.callees)
            if ix.kind(p) == "program" and ix.kind(path) in ("job", "proc")
        }
        touched = set().union(
            *(ix.changes.get(p, set()) for p in changed | changed_members | runs)
        )
        groups["changes"] = [_store_item(ix, s) for s in sorted(touched)]
        moved = programs | changed_members | runs | ix.closure({path}, ix.callees)
        nxt = {r for s in touched for r in ix.readers.get(s, set())} - moved
        groups["read_next"] = [_item(ix, "f:" + p) for p in nxt]
    shaped = [_group(k, groups[k]) for k, _ in _GROUPS if groups.get(k)]
    return {
        "target": target,
        "groups": shaped,
        "total": sum(g["total"] for g in shaped),
    }
