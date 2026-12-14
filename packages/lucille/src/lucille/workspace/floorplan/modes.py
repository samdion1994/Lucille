"""What the map's three modes read beyond the plain graph.

The viewer opens in one of three modes (``ui/10-modes.js``): Analyst (the
business areas, journeys and datasets in plain names), Developer (members,
calls, copybooks and line numbers) and Architect (online and batch side by
side, the data they share, and where the code is biggest). Every mode reads
the same ``graph.json``; this module adds the two parts only some modes
show:

- ``code`` (Developer): per program, what it calls, copies and reads or
  writes, each with the lines the scan recorded;
- ``architect`` (Architect): the online areas, the batch schedules, the
  datasets and databases both halves use, the biggest programs, and the
  lanes-and-columns diagram (``architect_diagram.py``).
"""

from __future__ import annotations

from collections import defaultdict
from collections.abc import Iterable
from typing import Any

from lucille.workspace.floorplan.architect_diagram import build_diagram, online_evidence
from lucille.workspace.floorplan.scan_data import ScanData, ScanLink, access_type

#: The modes, the first being the default.
MODES = ("analyst", "developer", "architect")
#: ``architecture.json``'s audience -> the mode a map opens in.
AUDIENCE_MODE = {"everyone": "analyst", "developers": "developer"}

#: Connection types that read, and that change, a dataset, table or database.
_READS = frozenset(
    {
        "reads_file",
        "COBOL_DATASET_READS",
        "reads_table",
        "reads_database",
        "fetches_cursor",
    }
)
_WRITES = frozenset(
    {
        "writes_file",
        "COBOL_DATASET_WRITES",
        "writes_table",
        "writes_database",
        "modifies_database",
        "creates_file",
        "creates_dataset",
    }
)
_USES = frozenset({"accesses_database", "uses_ims_segment", "accesses_file"})
#: Lines kept per name, at most.
MAX_LINES = 12
#: Data cards and hot spots the Architect board shows, at most.
MAX_SHARED = 12
MAX_HOT = 6


def default_mode(mode: str | None, audience: str | None = None) -> str:
    """The mode a map opens in: *mode* (``build --mode``) when given, else
    the one ``architecture.json``'s *audience* implies, else Analyst."""
    if mode in MODES:
        return mode
    return AUDIENCE_MODE.get(audience or "", MODES[0])


# ---------- Developer: calls, copies and data per program ----------


def _lines(found: Iterable[int | None]) -> list[int]:
    return sorted({n for n in found if n})[:MAX_LINES]


def _access(types: set[str]) -> str:
    read = bool(types & _READS)
    write = bool(types & _WRITES)
    if read and write:
        return "read, write"
    return "write" if write else "read" if read else "use"


def _program_facts(links: list[ScanLink], paths: dict[int, str]) -> dict[str, Any]:
    calls: dict[str, list[ScanLink]] = defaultdict(list)
    copies: dict[str, list[ScanLink]] = defaultdict(list)
    data: dict[tuple[str, str], list[ScanLink]] = defaultdict(list)
    for link in links:
        if link.type == "calls":
            calls[link.target_name].append(link)
        elif link.type == "includes":
            copies[link.target_name].append(link)
        elif link.type in _READS | _WRITES | _USES:
            data[(link.target_name, link.target_kind)].append(link)

    def named(rows: dict[str, list[ScanLink]], cics: bool = False) -> list[list[Any]]:
        out = []
        for name, found in sorted(rows.items()):
            target = next((paths[x.target_id] for x in found if x.target_id), "")
            entry: list[Any] = [name, _lines(x.line for x in found), target]
            if cics:
                # every kind of call: "CALL/XCTL" when a program both CALLs
                # and XCTLs to it; "" when every call is a plain CALL
                kinds = {
                    str(x.detail.get("cics_command") or "CALL").upper() for x in found
                }
                entry.append("" if kinds == {"CALL"} else "/".join(sorted(kinds)))
            out.append(entry)
        return out

    facts: dict[str, Any] = {}
    if calls:
        facts["calls"] = named(calls, cics=True)
    if copies:
        facts["copies"] = named(copies)
    if data:
        facts["data"] = [
            [
                name,
                kind,
                _access({x.type for x in found}),
                _lines(x.line for x in found),
            ]
            for (name, kind), found in sorted(data.items())
        ]
    return facts


def build_code(scan: ScanData) -> dict[str, dict[str, Any]]:
    """Per program path: ``calls`` and ``copies`` as ``[name, lines,
    target path or "", (CICS command)]`` and ``data`` as ``[name, kind,
    access, lines]`` (access ``read``, ``write``, ``read, write`` or
    ``use``)."""
    paths = {f.id: f.path for f in scan.files}
    by_source: dict[int, list[ScanLink]] = defaultdict(list)
    for link in scan.links:
        by_source[link.source_id].append(link)
    out: dict[str, dict[str, Any]] = {}
    for f in scan.files:
        if f.kind != "program":
            continue
        facts = _program_facts(by_source[f.id], paths)
        if facts:
            out[f.path] = facts
    return out


# ---------- Architect: online, batch and what they share ----------


def _closure(start: set[str], calls: dict[str, set[str]]) -> set[str]:
    seen = set(start)
    todo = list(start)
    while todo:
        for nxt in calls.get(todo.pop(), ()):
            if nxt not in seen:
                seen.add(nxt)
                todo.append(nxt)
    return seen


def _sides(graph: dict[str, Any], scan: ScanData) -> tuple[set[str], set[str]]:
    """The member paths on the online side (transactions, their programs,
    programs with CICS or MQ calls or an IMS MPP / IFP region that no job
    step runs, and what those call) and on the batch side (jobs, PROCs, the
    programs they run, IMS BMP and DL/I batch programs, and what those
    call). A program both use is on both."""
    paths = {f.id: f.path for f in scan.files}
    kinds = {f.path: f.kind for f in scan.files}
    calls: dict[str, set[str]] = defaultdict(set)
    run: set[str] = set()
    for link in scan.links:
        target = paths.get(link.target_id) if link.target_id else None
        source = paths.get(link.source_id)
        if not target or not source or source == target:
            continue
        if link.type == "calls":
            calls[source].add(target)
        elif (
            link.type == "executes"
            and kinds.get(source) in ("job", "proc")
            and link.source_kind != "transaction"  # a DFHCSDUP DEFINE, not a step
        ):
            run.add(target)
    batch_run = _closure(run, calls)
    online_start = {
        r["f"] for r in graph.get("routes", []) if kinds.get(r["f"]) == "program"
    }
    online_start |= {  # an area also holds its jobs and the programs they run
        f["p"]
        for f in graph["files"]
        if str(f.get("n", "")).startswith("area.")
        and kinds.get(f["p"]) == "program"
        and f["p"] not in batch_run
    }
    evidence = online_evidence(scan)
    online_start |= {
        p
        for p, found in evidence.items()
        if found & {"cics", "ims_online", "mq"} and p not in run
    }
    online = _closure(online_start, calls)
    jobs = {p for p, k in kinds.items() if k in ("job", "proc")}
    # a BMP or DL/I batch program no scanned job runs is batch all the same
    ims_batch = {p for p, found in evidence.items() if "ims_batch" in found}
    batch = jobs | batch_run | _closure(ims_batch - online, calls)
    return online, batch


def _side_counts(
    paths: Iterable[str], online: set[str], batch: set[str]
) -> dict[str, list[str]]:
    out: dict[str, list[str]] = {"online": [], "batch": []}
    for p in sorted(set(paths)):
        if p in online:
            out["online"].append("f:" + p)
        if p in batch:
            out["batch"].append("f:" + p)
    return out


def _online_lane(graph: dict[str, Any]) -> list[dict[str, Any]]:
    nodes = graph["nodes"]
    tops = [n for n in nodes if n["parent"] is None and n["id"].startswith("area.")]
    if not tops:
        tops = [n for n in nodes if n["parent"] is None and n["kind"] == "ui"]
    return [
        {
            "ref": "n:" + n["id"],
            "label": n["label"],
            "summary": n["summary"],
            "files": n["stats"]["files"],
            "loc": n["stats"]["loc"],
        }
        for n in tops
    ]


def _batch_lane(graph: dict[str, Any], jobs: list[str]) -> list[dict[str, Any]]:
    """The schedules (``sched.*`` flows), else the batch part's groups,
    else the batch part itself, else one card per job (*jobs*, paths)."""
    flows = [f for f in graph.get("flows", []) if str(f["id"]).startswith("sched.")]
    if flows:
        return [
            {
                "flow": f["id"],
                "label": str(f["title"]).removeprefix("Schedule "),
                "summary": f.get("description", ""),
                "jobs": len(f["steps"]),
                "refs": [s["ref"] for s in f["steps"]],
            }
            for f in flows
        ]
    groups = [n for n in graph["nodes"] if n["parent"] == "batch"]
    groups = groups or [n for n in graph["nodes"] if n["id"] == "batch"]
    if groups:
        return [
            {
                "ref": "n:" + n["id"],
                "label": n["label"],
                "summary": n["summary"],
                "jobs": n["stats"]["files"],
            }
            for n in groups
        ]
    names = {f["p"]: f for f in graph["files"]}
    return [
        {
            "ref": "f:" + p,
            "label": names[p]["name"],
            "summary": names[p].get("d", ""),
            "jobs": 1,
        }
        for p in sorted(jobs)[:MAX_SHARED]
        if p in names
    ]


def _access_by_member(scan: ScanData) -> dict[str, dict[str, set[str]]]:
    """Per member path: the connection types it has to each target name."""
    paths = {f.id: f.path for f in scan.files}
    out: dict[str, dict[str, set[str]]] = defaultdict(lambda: defaultdict(set))
    for link in scan.links:
        kind = access_type(link)
        if kind in _READS | _WRITES and link.source_id in paths:
            out[paths[link.source_id]][link.target_name].add(kind)
    return out


def _store_users(
    graph: dict[str, Any], scan: ScanData
) -> dict[str, dict[str, set[str]]]:
    """Per store card (dataset, table, IMS database): the member paths that
    read it, write it, or use it some other way. Datasets from
    ``graph.datasets``; every other ``data`` link reads or writes by the
    scan's connection types to the names it carries, else only uses."""
    access = _access_by_member(scan)
    users: dict[str, dict[str, set[str]]] = defaultdict(lambda: defaultdict(set))
    ids = {n["id"]: n for n in graph["nodes"]}
    by_name = {n["dataset"]: n["id"] for n in graph["nodes"] if n.get("dataset")}
    for d in graph.get("datasets", []):
        node = by_name.get(d["name"])
        if node:
            users[node]["read"].update(d["readers"])
            users[node]["write"].update(d["writers"])
    for row in graph["links"]:
        b = row["b"][2:]
        if row["k"] != "data" or not row["a"].startswith("f:") or b not in ids:
            continue
        node = ids[b]
        if node["kind"] != "external" or not node.get("parent"):
            continue
        member = row["a"][2:]
        found = access.get(member, {})
        types = set().union(*(found.get(n, set()) for n in row.get("names", [])))
        if types & _WRITES:
            users[b]["write"].add(member)
        if types & _READS:
            users[b]["read"].add(member)
        if not types:
            users[b]["use"].add(member)
    return users


def _shared_data(
    graph: dict[str, Any],
    scan: ScanData,
    sides: tuple[set[str], set[str]],
    programs: set[str],
) -> list[dict[str, Any]]:
    """The stores two or more members use, at least one a program (a
    library only jobs name, such as the compiler's, is not data)."""
    ids = {n["id"]: n for n in graph["nodes"]}
    cards = []
    online, batch = sides
    for node_id, found in _store_users(graph, scan).items():
        everyone = found["read"] | found["write"] | found["use"]
        split = _side_counts(everyone, online, batch)
        both = bool(split["online"]) and bool(split["batch"])
        if len(everyone) < 2 or not everyone & programs:
            continue
        node = ids[node_id]
        cards.append(
            {
                "ref": "n:" + node_id,
                "label": node["label"],
                "summary": node["summary"],
                "both": both,
                "writers": _side_counts(found["write"], online, batch),
                "readers": _side_counts(found["read"], online, batch),
                "users": sorted("f:" + p for p in everyone),
            }
        )
    cards.sort(key=lambda c: (not c["both"], -len(c["users"]), c["label"]))
    return cards


def _hot_spots(
    graph: dict[str, Any], online: set[str], batch: set[str], programs: set[str]
) -> list[dict[str, Any]]:
    degree: dict[str, int] = defaultdict(int)
    for row in graph["links"]:
        for end in (row["a"], row["b"]):
            if end.startswith("f:"):
                degree[end[2:]] += 1
    biggest = [f for f in graph["files"] if f["p"] in programs and f["loc"]]
    biggest.sort(key=lambda f: (-f["loc"], f["p"]))
    out = []
    for f in biggest[:MAX_HOT]:
        side = [
            s
            for s, members in (("online", online), ("batch", batch))
            if f["p"] in members
        ]
        out.append(
            {
                "ref": "f:" + f["p"],
                "label": f["name"],
                "loc": f["loc"],
                "links": degree[f["p"]],
                "sides": side,
                "cc": graph.get("code", {})
                .get(f["p"], {})
                .get("complexity", {})
                .get("max", 0),
            }
        )
    return out


#: Programs that move files to or from another system when a job step runs them.
TRANSFER_PROGRAMS = frozenset(
    {"FTP", "SFTP", "DMBATCH", "NDMBATCH", "XCOMJCL", "COZBATCH", "IKJFTP"}
)
#: Interface cards per kind, at most.
MAX_INTERFACES = 6


def _dataset_interfaces(
    graph: dict[str, Any], programs: set[str]
) -> list[dict[str, Any]]:
    """Datasets a program reads that nothing in the repository writes (they
    come from outside: no program and no job step writes them), and
    datasets a program writes that no program here reads (they go out), the most used first, at most :data:`MAX_INTERFACES`
    of each; temporary (``&&``) names left out."""
    nodes = {n["dataset"]: n for n in graph["nodes"] if n.get("dataset")}
    found: dict[str, list[dict[str, Any]]] = {"in": [], "out": []}
    for d in graph.get("datasets", []):
        node = nodes.get(d["name"])
        if node is None or d["name"].startswith("&"):
            continue
        readers = [p for p in d["readers"] if p in programs]
        writers = [p for p in d["writers"] if p in programs]
        if readers and not d["writers"]:
            kind, users = "in", d["readers"]
        elif writers and not readers:  # a job's DD on it (DISP=OLD) is no reader
            kind, users = "out", d["writers"]
        else:
            continue
        found[kind].append(
            {
                "kind": kind,
                "ref": "n:" + node["id"],
                "label": node["label"],
                "summary": d["name"],
                "users": sorted("f:" + p for p in users),
            }
        )
    for cards in found.values():  # the most used first
        cards.sort(key=lambda x: (-len(x["users"]), x["label"]))
    return found["in"][:MAX_INTERFACES] + found["out"][:MAX_INTERFACES]


def _program_interfaces(graph: dict[str, Any], scan: ScanData) -> list[dict[str, Any]]:
    """Programs that put or get MQ messages, and jobs that run a file
    transfer program."""
    out: list[dict[str, Any]] = []
    mq = sorted(
        {
            row["a"]
            for row in graph["links"]
            if row["a"].startswith("f:")
            and any(
                str(n).upper().startswith(("MQPUT", "MQGET"))
                for n in row.get("names", [])
            )
        }
    )
    if mq:
        out.append(
            {
                "kind": "mq",
                "ref": mq[0],
                "label": "MQ messages",
                "summary": "Programs that put or get messages on IBM MQ queues.",
                "users": mq,
            }
        )
    paths = {f.id: f.path for f in scan.files}
    transfer = sorted(
        {
            "f:" + paths[link.source_id]
            for link in scan.links
            if link.type == "executes"
            and link.target_name.upper() in TRANSFER_PROGRAMS
            and link.source_id in paths
        }
    )
    if transfer:
        out.append(
            {
                "kind": "transfer",
                "ref": transfer[0],
                "label": "File transfers",
                "summary": "Jobs that send or fetch files with FTP or Connect:Direct.",
                "users": transfer,
            }
        )
    return out


def build_architect(graph: dict[str, Any], scan: ScanData) -> dict[str, Any]:
    """The Architect board: ``online`` (the business areas), ``batch`` (the
    schedules, else the job groups), ``data`` (the datasets, tables and
    IMS databases two or more members use, those both halves use first,
    with writers and readers per side, at most :data:`MAX_SHARED`), ``hot``
    (the biggest programs, with their highest complexity when ``rules.py``
    ran), ``interfaces`` (datasets that come in or go out, MQ, file
    transfers), ``counts`` (``shared`` counts every store
    both halves use, not only those listed) and ``diagram``
    (:func:`~lucille.workspace.floorplan.architect_diagram.build_diagram`)."""
    online, batch = _sides(graph, scan)
    kinds = {f.path: f.kind for f in scan.files}
    programs = {p for p, k in kinds.items() if k == "program"}
    data = _shared_data(graph, scan, (online, batch), programs)
    jobs = [p for p, k in kinds.items() if k == "job"]
    return {
        "online": _online_lane(graph),
        "batch": _batch_lane(graph, jobs),
        "data": data[:MAX_SHARED],
        "hot": _hot_spots(graph, online, batch, programs),
        "interfaces": _program_interfaces(graph, scan)
        + _dataset_interfaces(graph, programs),
        "counts": {
            "online_programs": len(online & programs),
            "batch_programs": len(batch & programs),
            "jobs": len(jobs),
            "shared": sum(1 for d in data if d["both"]),
        },
        "diagram": build_diagram(
            graph, scan, _store_users(graph, scan), TRANSFER_PROGRAMS
        ),
    }
