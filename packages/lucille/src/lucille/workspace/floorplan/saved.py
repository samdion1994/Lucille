"""What is kept next to the map between builds, folded into each build.

- ``custom-flows.json``: flows asked for from the served map's Ask bar
  (``lu floorplan serve`` saves them), steps as stable refs (``n:``,
  ``f:``, ``route:TRAN <id>``, ``sym:<path>#<name>``); steps that no
  longer resolve are dropped.
- ``health-dismissed.json``: Health issues marked "not a problem" on the
  served map; they stay listed, set apart, and leave the counts.
- ``recent-work.json``: what an agent just changed, per task (floorplan's
  format: ``{updatedAt, tasks: [{title, request, summary, status, items:
  [{ref, change, note}]}]}``), shown as Recent work.
- ``.cache/last-build.json``: each member's sha256 at the last build. The
  members new or changed since then become a "Changed since the last map"
  Recent work task.
- ``.cache/described.json``: each described member's sha256 and
  description when the description was written or last reviewed. A member
  that changed since is *stale*: the build warns, and ``lu floorplan
  describe`` lists it again once and marks it reviewed.
"""

from __future__ import annotations

import json
import re
from dataclasses import dataclass, field
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from lucille.workspace.floorplan.scan_data import ScanData

CUSTOM_FLOWS = "custom-flows.json"
DISMISSED = "health-dismissed.json"
RECENT = "recent-work.json"
LAST_BUILD = Path(".cache") / "last-build.json"
DESCRIBED = Path(".cache") / "described.json"
#: Changed members listed in the Recent work task, at most.
MAX_CHANGED = 200
_ROUTE = re.compile(r"^([A-Za-z]+)\s+(\S+)$")


def read_json(path: Path) -> Any:
    """*path*'s JSON (a byte order mark is fine), or None when it is
    missing or not JSON."""
    try:
        return json.loads(path.read_text("utf-8-sig"))
    except (OSError, ValueError):
        return None


def write_json(path: Path, value: Any) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(value, indent=2, ensure_ascii=False) + "\n", "utf-8")


def as_list(value: Any) -> list[Any]:
    """*value* when it is a list, else an empty one."""
    return value if isinstance(value, list) else []


def as_dict(value: Any) -> dict[str, Any]:
    """*value* when it is a dict, else an empty one."""
    return value if isinstance(value, dict) else {}


def _list_in(path: Path, key: str, warnings: list[str]) -> list[Any]:
    if not path.exists():
        return []
    raw = read_json(path)
    value = raw.get(key) if isinstance(raw, dict) else None
    if not isinstance(value, list):
        warnings.append(f'{path.name} needs a "{key}" list; it was ignored')
        return []
    return value


class _Refs:
    """Map refs as people and agents write them, resolved on *graph*."""

    def __init__(self, graph: dict[str, Any]) -> None:
        self.nodes = {n["id"] for n in graph["nodes"]}
        self.files = {f["p"] for f in graph["files"]}
        self.routes = {f"{r['m']} {r['p']}": i for i, r in enumerate(graph["routes"])}
        self.symbols = {
            f"{f['p']}#{s[0]}": f"s:{f['p']}#{i}"
            for f in graph["files"]
            for i, s in reversed(list(enumerate(f.get("s") or [])))
        }

    def resolve(self, ref: Any) -> str | None:
        if not isinstance(ref, str):
            return None
        if ref.startswith("sym:"):
            # the viewer saves a symbol by its name: "sym:<path>#<name>"
            return self.symbols.get(ref[4:])
        s = ref.strip().removeprefix("./")
        s = re.sub(r"^(route:|file:)", "", s)
        if s.startswith("n:"):
            return s if s[2:] in self.nodes else None
        if s.startswith("f:"):
            return s if s[2:] in self.files else None
        if s in self.nodes:
            return "n:" + s
        if s in self.files:
            return "f:" + s
        m = _ROUTE.match(s)
        index = self.routes.get(f"{m.group(1).upper()} {m.group(2)}") if m else None
        return f"r:{index}" if index is not None else None


def _text(value: Any, limit: int) -> str:
    return value[:limit] if isinstance(value, str) else ""


def add_custom_flows(out: Path, graph: dict[str, Any], warnings: list[str]) -> None:
    """Append the flows in ``custom-flows.json`` to ``graph["flows"]``."""
    refs, dropped = _Refs(graph), 0
    taken = {f["id"] for f in graph["flows"]}
    for flow in _list_in(out / CUSTOM_FLOWS, "flows", warnings):
        if not isinstance(flow, dict) or not isinstance(flow.get("id"), str):
            continue
        raw = as_list(flow.get("steps"))
        steps = [
            {"ref": ref, "note": _text(s.get("note"), 2000)}
            for s in raw
            if isinstance(s, dict) and (ref := refs.resolve(s.get("ref")))
        ]
        dropped += len(raw) - len(steps)
        if len(steps) >= 2 and flow["id"] not in taken:
            taken.add(flow["id"])
            graph["flows"].append(
                {
                    "id": flow["id"][:100],
                    "title": _text(flow.get("title"), 200) or "Flow",
                    "description": _text(flow.get("description"), 1000),
                    "steps": steps,
                    "custom": True,
                }
            )
    if dropped:
        warnings.append(
            f"{dropped} step(s) in {CUSTOM_FLOWS} point at members no longer on "
            "the map and were left out"
        )


def dismissal_for(issue: dict[str, Any], dismissed: list[dict[str, Any]]) -> bool:
    """Whether *dismissed* still covers *issue* (floorplan's rule: same id
    and severity, and no location it did not list)."""
    d = next((x for x in dismissed if x.get("id") == issue["id"]), None)
    if d is None or (d.get("severity") and d["severity"] != issue["severity"]):
        return False
    then, now = d.get("file_counts"), issue.get("file_counts")
    if isinstance(then, dict) and isinstance(now, dict):
        # every finding counted, not the first MAX_ITEMS locations
        return all(n <= _count(then.get(f)) for f, n in now.items())
    left: dict[str, int] = {}
    for loc in d.get("locations") or []:
        f = re.sub(r":[^:]*$", "", str(loc))
        left[f] = left.get(f, 0) + 1
    for loc in issue.get("locations") or []:
        if not left.get(loc["file"]):
            return False
        left[loc["file"]] -= 1
    return True


def _count(value: Any) -> int:
    return value if isinstance(value, int) else 0


def add_dismissed(out: Path, health: dict[str, Any], warnings: list[str]) -> None:
    """Fold ``health-dismissed.json`` into *health*, with a ``summary`` of
    the issues still open."""
    dismissed = [
        d
        for d in _list_in(out / DISMISSED, "dismissed", warnings)
        if isinstance(d, dict) and isinstance(d.get("id"), str)
    ]
    summary = {"high": 0, "medium": 0, "low": 0}
    for issue in health["issues"]:
        if not dismissal_for(issue, dismissed):
            summary[issue["severity"]] += 1
    health["summary"] = summary
    if dismissed:
        health["dismissed"] = dismissed


@dataclass
class Recent:
    """The graph's ``recent``, being put together."""

    tasks: list[dict[str, Any]] = field(default_factory=list)
    items: list[dict[str, Any]] = field(default_factory=list)
    updated: str = ""

    def task(self, title: str, request: str, summary: str, status: str = "") -> int:
        entry = {"title": title, "request": request, "summary": summary}
        if status:
            entry["status"] = status
        self.tasks.append(entry)
        return len(self.tasks) - 1

    def as_json(self) -> dict[str, Any] | None:
        if not self.items:
            return None
        return {"updatedAt": self.updated, "tasks": self.tasks, "items": self.items}


def _agent_work(out: Path, refs: _Refs, recent: Recent, warnings: list[str]) -> None:
    path = out / RECENT
    tasks = _list_in(path, "tasks", warnings)
    raw = read_json(path) if tasks else None
    if isinstance(raw, dict) and isinstance(raw.get("updatedAt"), str):
        recent.updated = raw["updatedAt"]
    missing = []
    for t in tasks:
        if not isinstance(t, dict) or not isinstance(t.get("title"), str):
            continue
        index = recent.task(
            t["title"][:200],
            _text(t.get("request"), 2000),
            _text(t.get("summary"), 2000),
            _text(t.get("status"), 100),
        )
        for it in as_list(t.get("items")):
            ref = refs.resolve(it.get("ref")) if isinstance(it, dict) else None
            if ref is None:
                missing.append(str(it.get("ref") if isinstance(it, dict) else it))
                continue
            recent.items.append(
                {
                    "id": ref,
                    "task": index,
                    "change": "new" if it.get("change") == "new" else "changed",
                    "note": _text(it.get("note"), 2000),
                }
            )
    if missing:
        warnings.append(
            f"{RECENT}: {len(missing)} ref(s) are not on the map and were left out: "
            + ", ".join(missing[:5])
        )


def snapshot(scan: ScanData) -> dict[str, str]:
    """Each member's sha256, as ``.cache/last-build.json`` keeps them."""
    return {f.path: f.sha256 for f in scan.files if f.sha256}


def _changes(out: Path, now: dict[str, str], recent: Recent) -> None:
    raw = read_json(out / LAST_BUILD)
    if not isinstance(raw, dict) or not isinstance(raw.get("files"), dict):
        return
    before: dict[str, Any] = raw["files"]
    new = [p for p in now if p not in before]
    changed = [p for p in now if p in before and before[p] != now[p]]
    gone = sum(1 for p in before if p not in now)
    if not new and not changed:
        return
    when = raw.get("at") if isinstance(raw.get("at"), str) else ""
    parts = [f"{len(new)} new", f"{len(changed)} changed"]
    if gone:
        parts.append(f"{gone} removed")
    index = recent.task(
        "Changed since the last map",
        "",
        f"{', '.join(parts)} member(s) since the map was last built"
        f"{f' ({when})' if when else ''}.",
    )
    listed = [(p, "new") for p in new] + [(p, "changed") for p in changed]
    recent.items += [
        {"id": f"f:{p}", "task": index, "change": kind, "note": ""}
        for p, kind in listed[:MAX_CHANGED]
    ]
    recent.updated = recent.updated or _now()


def _now() -> str:
    return datetime.now(UTC).strftime("%Y-%m-%dT%H:%M:%SZ")


def add_recent(
    out: Path, graph: dict[str, Any], now: dict[str, str], warnings: list[str]
) -> None:
    """Set ``graph["recent"]`` from ``recent-work.json`` and the members
    changed since the last build (none on the first)."""
    recent = Recent()
    refs = _Refs(graph)
    _agent_work(out, refs, recent, warnings)
    _changes(out, {p: s for p, s in now.items() if p in refs.files}, recent)
    value = recent.as_json()
    if value is not None:
        graph["recent"] = value


def save_snapshot(out: Path, now: dict[str, str]) -> None:
    write_json(out / LAST_BUILD, {"at": _now(), "files": now})


def stale_descriptions(
    out: Path, described: dict[str, dict[str, str]], now: dict[str, str]
) -> list[str]:
    """The described members whose source changed since the description was
    recorded. Records descriptions not seen before, or whose text changed."""
    raw = read_json(out / DESCRIBED)
    record: dict[str, Any] = raw if isinstance(raw, dict) else {}
    stale = []
    for path, desc in described.items():
        sha = now.get(path)
        if not sha:
            continue
        seen = record.get(path)
        if not isinstance(seen, dict) or seen.get("d") != desc.get("d"):
            record[path] = {"sha": sha, "d": desc.get("d", "")}
        elif seen.get("sha") != sha:
            stale.append(path)
    write_json(out / DESCRIBED, record)
    return stale


def mark_reviewed(out: Path, paths: list[str], now: dict[str, str]) -> None:
    """Accept the descriptions of *paths* as they stand for the current
    source (``lu floorplan describe`` listed them for review)."""
    raw = read_json(out / DESCRIBED)
    record: dict[str, Any] = raw if isinstance(raw, dict) else {}
    for path in paths:
        if isinstance(record.get(path), dict) and now.get(path):
            record[path]["sha"] = now[path]
    write_json(out / DESCRIBED, record)
