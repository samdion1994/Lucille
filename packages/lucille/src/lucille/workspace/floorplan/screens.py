"""The map's Screens menu: start from what people see and open everything
behind it.

A screen is a CICS transaction (from the CSD) whose program is in the
checkout, or a BMS mapset a program sends (``MAPSET('X')`` in its source)
that no transaction reaches (named by its program's header comment, else
the heading on it). Behind each: the program it starts (``screen``), the BMS members of the mapsets
that program sends (``part``), the programs it CALLs or LINKs to, two deep
(``server``; a transfer of control with XCTL is no work behind the screen
but a screen it goes to), and the datasets, tables and IMS databases those
programs read or change (``data``). ``next`` lists the programs it hands
control to (XCTL, or a dispatcher's next-program item), ``journey`` the
flow that walks to it from sign-on (``graph.more_flows``).
"""

from __future__ import annotations

import re
from collections import Counter, defaultdict
from pathlib import Path
from typing import Any

from lucille.defs.bms import parse_bms
from lucille.workspace.floorplan.scan_data import ScanData

_MAPSET = re.compile(r"MAPSET\s*\(\s*['\"]?([A-Z0-9@#$]{1,8})", re.IGNORECASE)
_DATA_PARTS = ("ext.db2.", "ext.ims.", "ext.cics.", "ext.datasets.")
#: Programs followed from the one a screen starts, in calls.
CALL_DEPTH = 2
#: Items behind one screen, at most.
MAX_BEHIND = 30
#: Hand-offs that move to another screen rather than call for work.
_MOVES = {"XCTL", "NEXT"}


def mapsets(scan: ScanData, root: Path) -> tuple[dict[str, str], dict[str, list[str]]]:
    """Mapset name -> its BMS member's path, and program path -> the mapset
    names its source sends."""
    defined: dict[str, str] = {}
    for f in scan.files:
        if f.kind == "bms":
            defined.setdefault(f.name.upper(), f.path)
    sends: dict[str, list[str]] = {}
    if not defined:
        return defined, sends
    for f in scan.files:
        if f.kind != "program":
            continue
        try:
            text = (root / f.path).read_text("utf-8", errors="replace")
        except OSError:
            continue
        names = sorted({m.upper() for m in _MAPSET.findall(text)})
        if names:
            sends[f.path] = names
    return defined, sends


class _Behind:
    def __init__(self, graph: dict[str, Any], moves: dict[str, dict[str, str]]) -> None:
        self.calls: dict[str, list[str]] = defaultdict(list)
        self.data: dict[str, set[str]] = defaultdict(set)
        for link in graph["links"]:
            a, b = link["a"], link["b"]
            if not a.startswith("f:"):
                continue
            if b.startswith("f:") and link["k"] == "call":
                if moves.get(a[2:], {}).get(b[2:]) not in _MOVES:
                    self.calls[a[2:]].append(b[2:])
            elif (
                link["k"] == "data"
                and b.startswith("n:")
                and b[2:].startswith(_DATA_PARTS)
            ):
                self.data[a[2:]].add(b[2:])

    def items(self, program: str, bms: list[str], name: str) -> list[dict[str, str]]:
        items = [{"id": f"f:{program}", "note": f"Starts {name}", "kind": "screen"}]
        items += [
            {"id": f"f:{p}", "note": "The screen layout (BMS map)", "kind": "part"}
            for p in bms
        ]
        seen, frontier = {program}, [program]
        for _ in range(CALL_DEPTH):
            nxt = []
            for p in frontier:
                for callee in self.calls.get(p, []):
                    if callee not in seen:
                        seen.add(callee)
                        nxt.append(callee)
                        items.append(
                            {
                                "id": f"f:{callee}",
                                "note": "A program it calls for work (CALL or LINK)",
                                "kind": "server",
                            }
                        )
            frontier = nxt
        stores = sorted({d for p in seen for d in self.data.get(p, ())})
        items += [
            {"id": f"n:{d}", "note": "Data it reads or changes", "kind": "data"}
            for d in stores
        ]
        return items[:MAX_BEHIND]


def _bms_layouts(defined: dict[str, str], root: Path) -> dict[str, list[dict[str, Any]]]:
    """Mapset name -> compact list of parsed BMS map layouts for UI preview."""
    parsed_files: dict[str, dict[str, list[dict[str, Any]]]] = {}
    layouts: dict[str, list[dict[str, Any]]] = {}
    for mapset_name, rel_path in defined.items():
        if rel_path not in parsed_files:
            file_maps: dict[str, list[dict[str, Any]]] = {}
            try:
                source = (root / rel_path).read_text("utf-8", errors="replace")
            except OSError:
                parsed_files[rel_path] = file_maps
            else:
                defs = parse_bms(source)
                for ms in defs.mapsets:
                    maps_out: list[dict[str, Any]] = []
                    for m in ms.maps:
                        fields_out: list[dict[str, Any]] = []
                        for f in m.fields:
                            if f.row is None or f.column is None:
                                continue
                            entry: dict[str, Any] = {
                                "k": f.kind,
                                "r": f.row,
                                "c": f.column,
                            }
                            if f.name:
                                entry["n"] = f.name
                            if f.length is not None:
                                entry["l"] = f.length
                            if f.initial is not None:
                                entry["i"] = f.initial
                            if f.attributes:
                                entry["a"] = f.attributes
                            if f.color:
                                entry["clr"] = f.color
                            if f.occurs is not None:
                                entry["occ"] = f.occurs
                            fields_out.append(entry)
                        m_out: dict[str, Any] = {
                            "mapset": ms.name,
                            "map": m.name,
                            "rows": m.rows,
                            "cols": m.columns,
                            "file": rel_path,
                            "fields": fields_out,
                        }
                        if m.origin_line is not None:
                            m_out["ol"] = m.origin_line
                        if m.origin_column is not None:
                            m_out["oc"] = m.origin_column
                        maps_out.append(m_out)
                    file_maps[ms.name] = maps_out
                parsed_files[rel_path] = file_maps
        if mapset_name in parsed_files[rel_path]:
            layouts[mapset_name] = parsed_files[rel_path][mapset_name]
    return layouts


def _journeys(
    graph: dict[str, Any], moves: dict[str, dict[str, str]]
) -> dict[str, str]:
    """Program path -> the flow in ``more_flows`` that walks to it."""
    journeys = {f["about"]: f["id"] for f in graph.get("more_flows", [])}
    # a screen with no journey of its own takes the journey to the logic it
    # LINKs to (BankDemo's SBANK50P -> BBANK50P), else that of a program
    # LINKing to it
    links = [
        (caller, target)
        for caller, targets in sorted(moves.items())
        for target, how in targets.items()
        if how == "LINK"
    ]
    for caller, target in links:
        if target in journeys:
            journeys.setdefault(caller, journeys[target])
    for caller, target in links:
        if caller in journeys:
            journeys.setdefault(target, journeys[caller])
    return journeys


def _app(path: str, owner: dict[str, str], parent: dict[str, str | None]) -> str:
    node: str | None = owner.get(path, "unassigned")
    while node is not None and parent.get(node) is not None:
        node = parent[node]
    return node or "unassigned"


#: Canonical order of transaction transport/interface tags.
_TAG_ORDER = ("CICS", "BMS", "IMS", "MQ")
_MQ_CALLS = ("MQGET", "MQPUT", "MQOPEN", "MQCONN")


def _program_tags(
    scan: ScanData, sends: dict[str, list[str]], cics_programs: set[str]
) -> dict[str, set[str]]:
    """Per-program transport/interface tags: CICS, BMS, IMS, MQ."""
    by_id = {f.id: f.path for f in scan.files}
    tags: dict[str, set[str]] = defaultdict(set)
    for p in cics_programs:
        tags[p].add("CICS")
    for p in sends:
        tags[p].add("BMS")
    ep_tags = {
        "cics_transaction": "CICS",
        "cics_program": "CICS",
        "ims_transaction": "IMS",
        "mq_listener": "MQ",
    }
    for ep in scan.entry_points:
        tag = ep_tags.get(ep.kind)
        path = by_id.get(ep.file_id, "")
        if tag and path:
            tags[path].add(tag)
    for link in scan.links:
        if link.type == "calls" and link.target_name.upper().startswith(_MQ_CALLS):
            path = by_id.get(link.source_id, "")
            if path:
                tags[path].add("MQ")
    return tags


def _ordered_tags(found: set[str]) -> list[str]:
    return [t for t in _TAG_ORDER if t in found]


def build_screens(
    graph: dict[str, Any],
    scan: ScanData,
    root: Path,
    moves: dict[str, dict[str, str]] | None = None,
    titles: dict[str, str] | None = None,
    purposes: dict[str, str] | None = None,
) -> list[dict[str, Any]]:
    """The graph's ``screens``, in app then name order. *moves* is how each
    CICS program hands control on (``online.Moves``), *titles* the heading
    on each member's screen (``online.screen_titles``), *purposes* each
    member's header comment (``purpose.py``): a screen with no heading of
    its own, or one three screens share, is named by its program's."""
    moves = moves or {}
    titles = titles or {}
    purposes = purposes or {}
    defined, sends = mapsets(scan, root)
    layouts = _bms_layouts(defined, root)
    behind = _Behind(graph, moves)
    owner = {f["p"]: f["n"] for f in graph["files"]}
    parent = {n["id"]: n["parent"] for n in graph["nodes"]}
    names = {f["p"]: f for f in graph["files"]}
    programs = {f.path for f in scan.files if f.kind == "program"}
    cics_routes = {
        r["f"] for r in graph["routes"] if r["m"] == "TRAN" and r["f"] in programs
    }
    tag_map = _program_tags(scan, sends, cics_routes)
    journeys = _journeys(graph, moves)
    screens: dict[str, dict[str, Any]] = {}

    def label(path: str) -> str:
        return titles.get(path) or names[path]["name"] if path in names else path

    def add(
        sid: str,
        url: str,
        program: str,
        name: str,
        description: str,
        fw: str = "cics",
        extra_tag: str = "",
    ) -> None:
        bms = [defined[m] for m in sends.get(program, []) if m in defined]
        found_tags = set(tag_map.get(program, ()))
        if extra_tag:
            found_tags.add(extra_tag)
        screen: dict[str, Any] = {
            "id": sid,
            "url": url,
            "file": program,
            "app": _app(program, owner, parent),
            "fw": fw,
            "tags": _ordered_tags(found_tags),
            "name": name,
            "description": description,
            "behind": behind.items(program, bms, url),
            "next": [
                {"file": target, "name": label(target), "how": how}
                for target, how in sorted(moves.get(program, {}).items())
                if how in _MOVES and target != program and target in names
            ],
        }
        if program in journeys:
            screen["journey"] = journeys[program]
        bms_maps = [
            m
            for ms_name in sends.get(program, [])
            for m in layouts.get(ms_name, ())
        ]
        if bms_maps:
            screen["bms_maps"] = bms_maps
        screens[sid] = screen

    reached: set[str] = set()
    started: set[str] = set()
    for route in graph["routes"]:
        program = route["f"]
        if route["m"] != "TRAN" or program not in programs or program in started:
            continue
        started.add(program)
        reached.update(sends.get(program, []))
        add(
            f"screen:tran:{route['p']}",
            f"TRAN {route['p']}",
            program,
            route["name"],
            route["d"],
            extra_tag="CICS",
        )
    for program, sent in sends.items():
        for mapset in sent:
            if mapset in defined and mapset not in reached:
                reached.add(mapset)
                # no transaction names it: its program's header comment says
                # what it is for better than the first literal on the map
                title = titles.get(defined[mapset]) or titles.get(program)
                add(
                    f"screen:map:{mapset}",
                    f"MAPSET {mapset}",
                    program,
                    purposes.get(program) or title or f"Map {mapset}",
                    names[program]["d"] if program in names else "",
                    extra_tag="BMS",
                )
    _add_entry_transactions(scan, programs, started, names, purposes, add)
    _rename_shared(list(screens.values()), purposes)
    return sorted(screens.values(), key=lambda s: (s["app"], s["name"]))


def _add_entry_transactions(
    scan: ScanData,
    programs: set[str],
    started: set[str],
    names: dict[str, dict[str, Any]],
    purposes: dict[str, str],
    add: Any,
) -> None:
    """Include IMS transaction and MQ listener entry points (API/message
    programs without a BMS screen) in the Transactions menu."""
    by_id = {f.id: f.path for f in scan.files}
    kinds = {
        "ims_transaction": ("ims", "IMS", "IMS"),
        "mq_listener": ("mq", "MQ", "MQ"),
    }
    for ep in scan.entry_points:
        spec = kinds.get(ep.kind)
        if spec is None:
            continue
        program = by_id.get(ep.file_id, "")
        if not program or program not in programs or program in started:
            continue
        started.add(program)
        fw, prefix, tag = spec
        add(
            f"screen:{fw}:{ep.name}",
            f"{prefix} {ep.name}",
            program,
            purposes.get(program)
            or (names[program]["name"] if program in names else ep.name),
            names[program]["d"] if program in names else "",
            fw=fw,
            extra_tag=tag,
        )


def _rename_shared(screens: list[dict[str, Any]], purposes: dict[str, str]) -> None:
    """A heading three or more screens share ("General Insurance Customer
    Menu") tells them apart by their programs' header comments."""
    heading = {id(s): s["name"].rsplit(" (", 1)[0] for s in screens}
    count = Counter(heading.values())
    for screen in screens:
        own = purposes.get(screen["file"])
        if count[heading[id(screen)]] >= 3 and own:
            tran = screen["url"].removeprefix("TRAN ")
            screen["name"] = f"{own} ({tran})" if screen["url"] != tran else own
