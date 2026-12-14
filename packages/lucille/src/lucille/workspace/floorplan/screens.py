"""The map's Screens menu: start from what people see and open everything
behind it.

A screen is a CICS transaction (from the CSD) whose program is in the
checkout, or a BMS mapset a program sends (the scan's ``sends_map`` rows)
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

import os
import re
from collections import Counter, defaultdict
from collections.abc import Callable
from pathlib import Path
from typing import Any

from lucille.core.source_io import read_source
from lucille.defs.api import (
    BmsField,
    BmsMap,
    MfsField,
    MfsPage,
    parse_bms,
    parse_mfs,
)
from lucille.workspace.floorplan.scan_data import ScanData

_MAPSET_LIT = re.compile(r"MAPSET\s*\(\s*['\"]([A-Z0-9@#$]{1,8})", re.IGNORECASE)
_MAPSET_VAR = re.compile(r"MAPSET\s*\(\s*([A-Z0-9@#$-]+)\s*\)", re.IGNORECASE)
_COPY_BOOK = re.compile(r"\bCOPY\s+([A-Z0-9@#$]{1,8})\b", re.IGNORECASE)
#: Folders the MFS fallback walk never enters (dot folders are skipped too).
_SKIP_DIRS = {"floorplan", "node_modules", "__pycache__"}
_DATA_PARTS = ("ext.db2.", "ext.ims.", "ext.cics.", "ext.datasets.")
#: Programs followed from the one a screen starts, in calls.
CALL_DEPTH = 2
#: Items behind one screen, at most.
MAX_BEHIND = 30
#: Hand-offs that move to another screen rather than call for work.
_MOVES = {"XCTL", "NEXT"}


def _program_mapsets(text: str, defined: dict[str, str]) -> list[str]:
    """Extract BMS mapset names sent by a COBOL program (literals, VALUE vars, or COPY)."""
    found = {m.upper() for m in _MAPSET_LIT.findall(text)}
    for var in _MAPSET_VAR.findall(text):
        var_re = re.compile(
            rf"\b{re.escape(var)}\b[^.]*\bVALUE\s+['\"]([A-Z0-9@#$]{{1,8}})",
            re.IGNORECASE,
        )
        found.update(m.upper() for m in var_re.findall(text))
    resolved = {m for m in found if m in defined}
    if not resolved and _MAPSET_VAR.search(text):
        resolved = {m.upper() for m in _COPY_BOOK.findall(text) if m.upper() in defined}
    return sorted(resolved)


_MAP_TYPES = ("sends_map", "receives_map")


def mapsets(scan: ScanData, root: Path) -> tuple[dict[str, str], dict[str, list[str]]]:
    """Mapset name -> its BMS member's path, and program path -> the mapset
    names it sends or receives: the scan's ``sends_map`` / ``receives_map``
    rows (a mapset a data name holds included). A program the scan could
    not parse, one in a language with no such rows (PL/I, assembler), or a
    scan from before those rows, is read instead: a literal ``MAPSET('X')``,
    a data name's ``VALUE``, else a COPY naming a defined mapset."""
    defined: dict[str, str] = {}
    for f in scan.files:
        if f.kind == "bms":
            defined.setdefault(f.name.upper(), f.path)
    sends: dict[str, list[str]] = {}
    if not defined:
        return defined, sends
    by_id = {f.id: f for f in scan.files}
    stored: dict[str, set[str]] = defaultdict(set)
    for link in scan.links:
        source = by_id.get(link.source_id)
        if (
            link.type in _MAP_TYPES
            and source is not None
            and link.target_kind == "mapset"
        ):
            stored[source.path].add(link.target_name.upper())
    for f in scan.files:
        if f.kind != "program":
            continue
        if f.path in stored:
            sends[f.path] = sorted(stored[f.path])
        elif not stored or f.parse_status == "error" or f.language != "cobol":
            names = _read_mapsets(root / f.path, defined)
            if names:
                sends[f.path] = names
    return defined, sends


def _read_mapsets(path: Path, defined: dict[str, str]) -> list[str]:
    try:
        text = read_source(path)
    except OSError:
        return []
    return _program_mapsets(text, defined)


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


def _bms_field_dict(field: BmsField) -> dict[str, Any] | None:
    """Serialize one positioned BMS field into its compact preview dict."""
    if field.row is None or field.column is None:
        return None
    entry: dict[str, Any] = {"k": field.kind, "r": field.row, "c": field.column}
    optional = (
        ("n", field.name),
        ("l", field.length),
        ("i", field.initial),
        ("a", field.attributes),
        ("clr", field.color),
        ("occ", field.occurs),
    )
    for key, val in optional:
        if val is not None and val != "" and val != []:
            entry[key] = val
    return entry


def _bms_map_dict(mapset_name: str, bms_map: BmsMap, rel_path: str) -> dict[str, Any]:
    """Serialize one BMS map and its positioned fields for UI preview."""
    fields_out = [
        item for f in bms_map.fields if (item := _bms_field_dict(f)) is not None
    ]
    m_out: dict[str, Any] = {
        "mapset": mapset_name,
        "map": bms_map.name,
        "rows": bms_map.rows,
        "cols": bms_map.columns,
        "file": rel_path,
        "fields": fields_out,
    }
    if bms_map.origin_line is not None:
        m_out["ol"] = bms_map.origin_line
    if bms_map.origin_column is not None:
        m_out["oc"] = bms_map.origin_column
    return m_out


def _parse_bms_file(root: Path, rel_path: str) -> dict[str, list[dict[str, Any]]]:
    """Read and serialize all mapsets from one BMS member."""
    try:
        source = read_source(root / rel_path)
    except OSError:
        return {}
    defs = parse_bms(source)
    return {
        ms.name: [_bms_map_dict(ms.name, m, rel_path) for m in ms.maps]
        for ms in defs.mapsets
    }


def _bms_layouts(
    defined: dict[str, str], root: Path
) -> dict[str, list[dict[str, Any]]]:
    """Mapset name -> compact list of parsed BMS map layouts for UI preview."""
    parsed_files: dict[str, dict[str, list[dict[str, Any]]]] = {}
    layouts: dict[str, list[dict[str, Any]]] = {}
    for mapset_name, rel_path in defined.items():
        if rel_path not in parsed_files:
            parsed_files[rel_path] = _parse_bms_file(root, rel_path)
        if mapset_name in parsed_files[rel_path]:
            layouts[mapset_name] = parsed_files[rel_path][mapset_name]
    return layouts


def _mfs_field_dict(field: MfsField) -> dict[str, Any] | None:
    """Serialize one positioned IMS MFS DFLD into its compact preview dict."""
    if field.row is None or field.column is None:
        return None
    entry: dict[str, Any] = {"k": field.kind, "r": field.row, "c": field.column}
    optional = (
        ("n", field.name),
        ("l", field.length),
        ("i", field.initial),
        ("a", field.attributes),
        ("clr", field.color),
    )
    for key, val in optional:
        if val is not None and val != "" and val != []:
            entry[key] = val
    return entry


def _mfs_page_dict(fmt_name: str, page: MfsPage, rel_path: str) -> dict[str, Any]:
    """Serialize one IMS MFS DPAGE for the 3270 UI preview."""
    fields_out = [item for f in page.fields if (item := _mfs_field_dict(f)) is not None]
    return {
        "kind": "mfs",
        "mapset": fmt_name,
        "map": page.name,
        "rows": page.rows,
        "cols": page.columns,
        "file": rel_path,
        "fields": fields_out,
    }


def _mfs_paths(scan: ScanData, root: Path) -> list[str]:
    """Relative paths of ``.mfs`` members from scan or filesystem fallback."""
    from_scan = [
        f.path for f in scan.files if f.kind == "mfs" or f.path.lower().endswith(".mfs")
    ]
    if from_scan or not root.is_dir():
        return sorted(set(from_scan))
    found: list[str] = []
    for folder, dirs, files in os.walk(root):
        # prune before descending: .git, caches and the map's own output
        dirs[:] = [d for d in dirs if not d.startswith(".") and d not in _SKIP_DIRS]
        base = Path(folder)
        found += [
            (base / name).relative_to(root).as_posix()
            for name in files
            if name.lower().endswith(".mfs")
        ]
    return sorted(found)


def _mfs_layouts(
    scan: ScanData, root: Path
) -> tuple[dict[str, list[dict[str, Any]]], dict[str, str], dict[str, str]]:
    """Parse all MFS files into ``(fmt_maps, msg_to_fmt, fmt_files)``."""
    fmt_maps: dict[str, list[dict[str, Any]]] = {}
    msg_to_fmt: dict[str, str] = {}
    fmt_files: dict[str, str] = {}
    for rel_path in _mfs_paths(scan, root):
        try:
            source = read_source(root / rel_path)
        except OSError:
            continue
        defs = parse_mfs(source)
        for fmt in defs.formats:
            pages = [_mfs_page_dict(fmt.name, pg, rel_path) for pg in fmt.pages]
            if pages:
                fmt_maps.setdefault(fmt.name, pages)
                fmt_files.setdefault(fmt.name, rel_path)
        for msg in defs.messages:
            if msg.fmt_name:
                msg_to_fmt.setdefault(msg.name, msg.fmt_name)
    return fmt_maps, msg_to_fmt, fmt_files


def _program_mfs_maps(
    root: Path,
    program: str,
    fmt_maps: dict[str, list[dict[str, Any]]],
    msg_to_fmt: dict[str, str],
) -> tuple[list[dict[str, Any]], list[str]]:
    """Find MFS layouts referenced by *program* via FMT or MSG (MOD/MID) name."""
    if not fmt_maps:
        return [], []
    try:
        upper = read_source(root / program).upper()
    except OSError:
        return [], []
    matched_fmts: list[str] = []
    for fmt_name in fmt_maps:
        if re.search(rf"\b{re.escape(fmt_name)}\b", upper):
            matched_fmts.append(fmt_name)
    for msg_name, fmt_name in msg_to_fmt.items():
        if fmt_name in fmt_maps and fmt_name not in matched_fmts:
            if re.search(rf"\b{re.escape(msg_name)}\b", upper):
                matched_fmts.append(fmt_name)
    maps = [pg for name in matched_fmts for pg in fmt_maps[name]]
    return maps, matched_fmts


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
_TAG_ORDER = ("CICS", "BMS", "IMS", "MFS", "MQ")
_MQ_CALLS = ("MQGET", "MQPUT", "MQOPEN", "MQCONN")


def _entry_programs(scan: ScanData) -> dict[int, str]:
    """Per entry point id, the path of the program it starts: its own file,
    or, for a transaction a definition member holds (an IMS system
    definition), the program its resolved row reaches, else the program of
    that name; none when it is not in the repository."""
    by_id = {f.id: f for f in scan.files}
    by_name: dict[str, str] = {}
    for f in scan.files:
        if f.kind == "program":
            by_name.setdefault(f.name.upper(), f.path)
    resolved: dict[tuple[int, str, str], str] = {}
    for link in scan.links:
        target = by_id.get(link.target_id) if link.target_id else None
        if (
            link.type == "executes"
            and link.source_kind == "ims_transaction"
            and target is not None
            and target.kind == "program"
        ):
            key = (link.source_id, link.source_name.upper(), link.target_name.upper())
            resolved.setdefault(key, target.path)
    out: dict[int, str] = {}
    for ep in scan.entry_points:
        own = by_id.get(ep.file_id)
        if own is not None and own.kind == "program":
            out[ep.id] = own.path
            continue
        found = next(
            (
                resolved[key]
                for n in ep.programs
                if (key := (ep.file_id, ep.name.upper(), n.upper())) in resolved
            ),
            "",
        ) or next((by_name[n.upper()] for n in ep.programs if n.upper() in by_name), "")
        if found:
            out[ep.id] = found
    return out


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
    started_by = _entry_programs(scan)
    for ep in scan.entry_points:
        tag = ep_tags.get(ep.kind)
        path = started_by.get(ep.id, "")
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


def _claim_mfs(
    root: Path,
    program: str,
    fw: str,
    tags: set[str],
    mfs_fmts: dict[str, list[dict[str, Any]]],
    mfs_msgs: dict[str, str],
    claimed: set[str],
) -> list[dict[str, Any]]:
    """The MFS pages an IMS *program* names (none for a non-IMS one),
    marking their formats claimed and tagging the screen ``MFS``."""
    if fw != "ims" and "IMS" not in tags:
        return []
    pages, matched = _program_mfs_maps(root, program, mfs_fmts, mfs_msgs)
    if pages:
        claimed.update(matched)
        tags.add("MFS")
    return pages


def _add_unclaimed_mfs(
    mfs_fmts: dict[str, list[dict[str, Any]]],
    mfs_files: dict[str, str],
    claimed: set[str],
    titles: dict[str, str],
    screens: dict[str, dict[str, Any]],
    add: Callable[..., None],
) -> None:
    """An MFS format no program claimed is a screen of its own."""
    for fmt_name, pages in mfs_fmts.items():
        if fmt_name in claimed:
            continue
        mfs_path = mfs_files[fmt_name]
        add(
            f"screen:mfs:{fmt_name}",
            f"MFS {fmt_name}",
            mfs_path,
            titles.get(mfs_path) or f"MFS {fmt_name}",
            f"IMS MFS format {fmt_name}",
            fw="ims",
            extra_tag="MFS",
            preset_maps=pages,
        )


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
    mfs_fmts, mfs_msgs, mfs_files = _mfs_layouts(scan, root)
    mfs_claimed: set[str] = set()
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
        preset_maps: list[dict[str, Any]] | None = None,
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
        if preset_maps is not None:
            bms_maps = preset_maps
        else:
            bms_maps = [
                m
                for ms_name in sends.get(program, [])
                for m in layouts.get(ms_name, ())
            ] or _claim_mfs(
                root, program, fw, found_tags, mfs_fmts, mfs_msgs, mfs_claimed
            )
        screen["tags"] = _ordered_tags(found_tags)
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
    _add_unclaimed_mfs(mfs_fmts, mfs_files, mfs_claimed, titles, screens, add)
    _rename_shared(list(screens.values()), purposes)
    return sorted(screens.values(), key=lambda s: (s["app"], s["name"]))


def _add_entry_transactions(
    scan: ScanData,
    programs: set[str],
    started: set[str],
    names: dict[str, dict[str, Any]],
    purposes: dict[str, str],
    add: Callable[..., None],
) -> None:
    """Include IMS transaction and MQ listener entry points (API/message
    programs without a BMS screen) in the Transactions menu."""
    kinds = {
        "ims_transaction": ("ims", "IMS", "IMS"),
        "mq_listener": ("mq", "MQ", "MQ"),
    }
    started_by = _entry_programs(scan)
    paths = {f.id: f.path for f in scan.files}
    # an IMS system definition's transaction codes are each their own menu
    # entry (``screen:imstran:<code>``), whatever else starts the program;
    # a program-only entry is one per program (``screen:<fw>:<program>``)
    codes: set[str] = set()
    for ep in scan.entry_points:
        spec = kinds.get(ep.kind)
        if spec is None:
            continue
        program = started_by.get(ep.id, "")
        if not program or program not in programs:
            continue
        fw, prefix, tag = spec
        if paths.get(ep.file_id) != program:  # a defined code, not the program
            if ep.name in codes:
                continue
            codes.add(ep.name)
            screen_id = f"screen:{fw}tran:{ep.name}"
        elif program in started:
            continue
        else:
            screen_id = f"screen:{fw}:{ep.name}"
        started.add(program)
        add(
            screen_id,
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
