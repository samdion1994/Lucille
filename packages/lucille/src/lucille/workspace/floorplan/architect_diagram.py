"""The Architect diagram: ``graph.architect.diagram``.

Numbered lanes for where work runs (CICS, IMS TM and MQ, batch, then the
copybooks programs share), columns from what starts work to what it
touches (entry, programs, data, out), nodes typed by what they are and
links typed by what they do. Python decides what is drawn, so the rules
are testable; ``ui/16-architect-diagram.js`` lays it out with the vendored
ELK and draws it.

A program sits in one lane: the first of CICS, IMS TM and MQ, batch that
reaches it (a lane's starting programs, closed over resolved calls). In
the batch lane a job is the node and the programs its steps run are chips
on it. A program nothing reaches (no transaction, screen, message or job
in the checkout starts it) is drawn in the batch lane as itself, tagged
"No job here". A store sits in the lane of its first writer, else its
first reader.
"""

from __future__ import annotations

import re
from collections import defaultdict
from collections.abc import Iterable, Mapping
from dataclasses import dataclass, field
from typing import Any

from lucille.scan import api as scan_api
from lucille.workspace.floorplan.datasets import cics_datasets
from lucille.workspace.floorplan.scan_data import ScanData, ScanLink

#: The lanes, in order: id, title, what it holds.
LANES = (
    ("cics", "Online · CICS", "screens, transactions and the programs behind them"),
    ("ims", "Online · IMS TM & MQ", "message-driven programs"),
    ("batch", "Batch · JCL", "jobs, with the programs their steps run"),
    ("copy", "Shared record layouts", "copybooks two or more programs compile in"),
)
#: The columns, left to right.
COLUMNS = ("Entry", "Programs", "Data", "Out")
ENTRY, PROGRAMS, DATA, OUT = range(4)
#: Above this many nodes, crowded lanes collapse (see :func:`_collapse`).
DENSE_NODES = 120
#: Program or job nodes a lane keeps before it collapses them by part.
LANE_CAP = 24
#: Stores a lane keeps, the most connected first; the rest become one node.
STORE_CAP = 30
#: Entry nodes (transactions, screens) a lane keeps before they become one.
ENTRY_CAP = 12
#: Copybooks drawn, the most shared first.
MAX_COPYBOOKS = 12
#: Chips (step programs) on a job node, and callees named on a chip.
MAX_CHIPS = 6
MAX_CALLEES = 3

#: Programs a COBOL program calls to reach IMS.
IMS_INTERFACES = frozenset({"CBLTDLI", "AIBTDLI", "CEETDLI", "PLITDLI", "ASMTDLI"})
#: Dataset name qualifiers that say a dataset is VSAM.
_VSAM_WORDS = ("KSDS", "ESDS", "RRDS", "LDS", "VSAM", "AIX")
_ORG_TAG = {"INDEXED": "KSDS", "RELATIVE": "RRDS"}
_GROUP_LABEL = {
    "vsam": "VSAM",
    "files": "Datasets",
    "db2": "DB2",
    "ims": "IMS DB",
    "cics": "CICS files",
}
_JOB_KINDS = ("job", "proc")
_DD_TYPES = frozenset({"depends_on_dataset", "creates_dataset"})


def ims_regions(scan: ScanData) -> dict[str, str]:
    """Per program path, the IMS region type that runs it (``MPP``, ``IFP``,
    ``BMP``, ``DLI``, ``DBB``; ``lucille.scan`` ``ims_regions``): from its
    job's ``DFSRRC00`` step, the IMS system definition, then its code."""
    files = {
        f.id: scan_api.FileRow(f.id, f.path, f.language, f.kind, f.name, f.traits)
        for f in scan.files
    }
    rows = [
        scan_api.ConnectionRow(
            link.source_id,
            link.source_name,
            link.source_kind,
            link.type,
            link.target_name,
            link.target_kind,
            link.target_id,
            link.resolution,
            link.line,
            link.detail,
        )
        for link in scan.links
        if link.type == "executes" and link.detail.get("region")
    ]
    found = scan_api.ims_regions(scan_api.ScanGraph(files, rows))
    return {files[i].path: r.region for i, r in found.items() if i in files}


def online_evidence(scan: ScanData) -> dict[str, set[str]]:
    """Per program path, what its links say about where it runs: ``cics``
    (an ``EXEC CICS`` command or CICS file), ``ims`` (a DL/I call),
    ``mq_get`` / ``mq_put`` (MQGET, MQPUT) and ``mq`` (any MQ call); and, for
    an IMS program, ``ims_online`` (an MPP or IFP serves transactions) or
    ``ims_batch`` (a BMP or DL/I batch program) with ``ims:<region>``. A
    DL/I call alone says nothing about the region: batch programs make them
    too."""
    paths = {f.id: f.path for f in scan.files if f.kind == "program"}
    out: dict[str, set[str]] = defaultdict(set)
    programs = set(paths.values())
    for program, region in ims_regions(scan).items():
        if program in programs:
            online = region in scan_api.IMS_ONLINE_REGIONS
            out[program] |= {"ims_online" if online else "ims_batch", f"ims:{region}"}
    for link in scan.links:
        path = paths.get(link.source_id)
        if path is None:
            continue
        detail = link.detail
        system = str(detail.get("system_type") or detail.get("interface") or "")
        if link.target_kind == "cics_file" or system == "CICS":
            out[path].add("cics")
        if system == "IMS" or link.target_name.upper() in IMS_INTERFACES:
            out[path].add("ims")
        if system == "MQ" or detail.get("dep_type") == "mq":
            out[path].add("mq")
            api = str(detail.get("mq_api") or link.target_name).upper()
            if api.startswith("MQGET"):
                out[path].add("mq_get")
            elif api.startswith("MQPUT"):
                out[path].add("mq_put")
    return out


def _closure(start: Iterable[str], calls: Mapping[str, Iterable[str]]) -> list[str]:
    """*start* and everything it reaches through *calls*, in reach order."""
    seen: dict[str, None] = dict.fromkeys(start)
    todo = list(seen)
    while todo:
        for nxt in calls.get(todo.pop(0), ()):
            if nxt not in seen:
                seen[nxt] = None
                todo.append(nxt)
    return list(seen)


@dataclass
class _Call:
    target: str
    verb: str
    dynamic: bool


@dataclass
class _Facts:
    """What the scan says, keyed by member path."""

    kinds: dict[str, str]
    names: dict[str, str]
    calls: dict[str, list[_Call]] = field(default_factory=lambda: defaultdict(list))
    runs: dict[str, list[str]] = field(default_factory=lambda: defaultdict(list))
    utilities: set[str] = field(default_factory=set)
    transfers: dict[str, set[str]] = field(default_factory=lambda: defaultdict(set))
    copies: dict[str, set[str]] = field(default_factory=lambda: defaultdict(set))
    #: DD name -> (dataset, job name) pairs, from the jobs' DD statements.
    dds: dict[str, set[tuple[str, str]]] = field(
        default_factory=lambda: defaultdict(set)
    )
    #: Dataset -> VSAM organisation tag, from the programs' file definitions.
    org: dict[str, str] = field(default_factory=dict)
    evidence: dict[str, set[str]] = field(default_factory=dict)

    def callees(self) -> dict[str, list[str]]:
        return {p: [c.target for c in cs] for p, cs in self.calls.items()}


def _organisations(scan: ScanData, paths: dict[int, str]) -> dict[str, str]:
    """Dataset -> ``KSDS`` / ``RRDS`` where a program bound to it by a job's
    DD defines the file ``ORGANIZATION INDEXED`` / ``RELATIVE``."""
    by_dd: dict[tuple[str, str], str] = {}
    for link in scan.links:
        if link.type != "file_io_manifest":
            continue
        files = link.detail.get("files")
        for spec in (files or {}).values() if isinstance(files, dict) else ():
            definition = spec.get("definition") or {}
            tag = _ORG_TAG.get(str(definition.get("organization") or ""))
            dd = str(definition.get("ddname") or "").upper()
            if tag and dd and link.source_id in paths:
                by_dd[(paths[link.source_id], dd)] = tag
    out: dict[str, str] = {}
    for link in scan.links:
        dd = str(link.detail.get("dd_name") or "").upper()
        tag = by_dd.get((paths.get(link.source_id, ""), dd))
        if tag and link.type.startswith("COBOL_DATASET_"):
            out.setdefault(link.target_name.upper(), tag)
    return out


def _facts(scan: ScanData, transfer_programs: frozenset[str]) -> _Facts:
    paths = {f.id: f.path for f in scan.files}
    facts = _Facts(
        kinds={f.path: f.kind for f in scan.files},
        names={f.path: f.name for f in scan.files},
    )
    for link in scan.links:
        source = paths.get(link.source_id)
        target = paths.get(link.target_id) if link.target_id else None
        if source is None:
            continue
        kind = facts.kinds.get(source)
        if link.type == "calls" and target and target != source:
            if facts.kinds.get(target) == "program":
                facts.calls[source].append(_call(link, target))
        elif link.type == "includes" and target:
            facts.copies[target].add(source)
        elif link.type == "executes" and kind in _JOB_KINDS:
            _executes(facts, link, source, target, transfer_programs)
        elif link.type in _DD_TYPES and kind in _JOB_KINDS:
            dd = str(link.detail.get("ddname") or "").upper()
            if dd:
                facts.dds[dd].add((link.target_name.upper(), facts.names[source]))
    facts.org = _organisations(scan, paths)
    facts.evidence = online_evidence(scan)
    return facts


def _call(link: ScanLink, target: str) -> _Call:
    verb = str(link.detail.get("cics_command") or "CALL").upper()
    return _Call(target, verb, bool(link.detail.get("is_dynamic")))


def _executes(
    facts: _Facts,
    link: ScanLink,
    source: str,
    target: str | None,
    transfer_programs: frozenset[str],
) -> None:
    if link.source_kind == "transaction":  # a DFHCSDUP DEFINE, not a step
        return
    if target and facts.kinds.get(target) == "program":
        if target not in facts.runs[source]:
            facts.runs[source].append(target)
        return
    name = link.target_name.upper()
    if name in transfer_programs:
        facts.transfers[source].add(name)
    elif link.resolution == "system" or not target:
        facts.utilities.add(name)


@dataclass
class _Diagram:
    nodes: dict[str, dict[str, Any]] = field(default_factory=dict)
    edges: dict[tuple[str, str, str], dict[str, Any]] = field(default_factory=dict)

    def node(
        self, node_id: str, lane: str, col: int, type_: str, label: str, **more: Any
    ) -> None:
        if node_id not in self.nodes:
            self.nodes[node_id] = {
                "id": node_id,
                "lane": lane,
                "col": col,
                "type": type_,
                "label": label,
                **{k: v for k, v in more.items() if v not in (None, "", [], 0)},
            }

    def edge(self, a: str, b: str, kind: str, label: str = "", note: str = "") -> None:
        if a == b or a not in self.nodes or b not in self.nodes:
            return
        key = (a, b, kind)
        found = self.edges.get(key)
        if found is None:
            row: dict[str, Any] = {"from": a, "to": b, "kind": kind}
            if label:
                row["label"] = label
            if note:
                row["note"] = note
            self.edges[key] = row
        elif label and label not in str(found.get("label", "")).split(" · "):
            found["label"] = (
                f"{found['label']} · {label}" if found.get("label") else label
            )


def _describe(text: str) -> str:
    """A file's ``d`` without the generated lead-in ("COBOL program: ")."""
    text = str(text or "").strip()
    head, sep, rest = text.partition(": ")
    if sep and len(head) < 30 and head.endswith(("program", "copybook", "map")):
        text = rest
    elif re.match(r"^[A-Za-z ]+(program|copybook|map)\.", text):
        return ""
    return text.rstrip(".")


def _lanes(
    graph: dict[str, Any], facts: _Facts
) -> tuple[dict[str, str], dict[str, set[str]]]:
    """Per program path its lane, and per lane the programs that start work."""
    kinds = facts.kinds
    programs = {p for p, k in kinds.items() if k == "program"}
    callees = facts.callees()
    batch_run = {p for steps in facts.runs.values() for p in steps}
    batch_closure = set(_closure(sorted(batch_run), callees))
    cics = {r["f"] for r in graph.get("routes", []) if r.get("f") in programs}
    cics |= {
        f["p"]
        for f in graph.get("files", [])
        if str(f.get("n", "")).startswith("area.")
        and f["p"] in programs
        and f["p"] not in batch_closure
    }
    ev = facts.evidence
    cics |= {p for p in programs if "cics" in ev.get(p, ()) and p not in batch_run}
    ims = {
        p
        for p in programs
        if ev.get(p, set()) & {"ims_online", "mq"}
        and p not in batch_run
        and p not in cics
    }
    roots = {"cics": cics, "ims": ims, "batch": batch_run}
    lane_of: dict[str, str] = {}
    for lane in ("cics", "ims", "batch"):
        for p in _closure(sorted(roots[lane]), callees):
            lane_of.setdefault(p, lane)
    return lane_of, roots


def _loose(facts: _Facts, lane_of: dict[str, str]) -> list[str]:
    """Programs no lane reaches, in name order."""
    return sorted(
        (p for p, k in facts.kinds.items() if k == "program" and p not in lane_of),
        key=lambda p: facts.names[p],
    )


def _members(
    facts: _Facts, lane_of: dict[str, str], loose: list[str]
) -> dict[str, list[str]]:
    """Per member path, the nodes that stand for it: a CICS or IMS program
    or one nothing reaches itself, a batch program the jobs that run it, a
    job itself."""
    draw: dict[str, list[str]] = defaultdict(list)
    for p, lane in lane_of.items():
        if lane != "batch":
            draw[p].append("f:" + p)
    for p in loose:
        draw[p].append("f:" + p)
    callees = facts.callees()
    for job in sorted(_jobs(facts)):
        draw[job].append("f:" + job)
        for p in _closure(facts.runs.get(job, []), callees):
            if lane_of.get(p) == "batch" and "f:" + job not in draw[p]:
                draw[p].append("f:" + job)
    return draw


def _jobs(facts: _Facts) -> list[str]:
    return [
        p
        for p, k in facts.kinds.items()
        if k == "job" or (k == "proc" and facts.runs.get(p))
    ]


def _loose_tag(evidence: set[str]) -> str:
    """``No job here``, naming an IMS batch program's region (``IMS BMP, no
    job here``)."""
    region = next((e[4:] for e in sorted(evidence) if e.startswith("ims:")), "")
    if region and "ims_batch" in evidence:
        return f"IMS {region}, no job here"
    return "No job here"


def _program_nodes(
    d: _Diagram,
    graph_files: dict[str, dict[str, Any]],
    facts: _Facts,
    lane_of: dict[str, str],
    roots: dict[str, set[str]],
    loose: list[str],
) -> None:
    for p in loose:
        f = graph_files.get(p, {})
        d.node(
            "f:" + p,
            "batch",
            PROGRAMS,
            "program",
            facts.names[p],
            sub=_describe(f.get("d", "")),
            tag=_loose_tag(facts.evidence.get(p, set())),
            loc=f.get("loc"),
            ref="f:" + p,
        )
    for p, lane in sorted(lane_of.items(), key=lambda x: facts.names[x[0]]):
        if lane == "batch":
            continue
        f = graph_files.get(p, {})
        ev = facts.evidence.get(p, set())
        if lane == "cics":
            tag = "CICS program"
        elif "ims_online" in ev and p in roots["ims"]:
            tag = "IMS IFP" if "ims:IFP" in ev else "IMS MPP"
        elif "mq" in ev:
            tag = "MQ program"
        else:
            tag = "Program"
        d.node(
            "f:" + p,
            lane,
            PROGRAMS,
            "program",
            facts.names[p],
            sub=_describe(f.get("d", "")),
            tag=tag,
            loc=f.get("loc"),
            ref="f:" + p,
        )
    callees = facts.callees()
    for job in sorted(_jobs(facts), key=lambda j: facts.names[j]):
        f = graph_files.get(job, {})
        chips = []
        for step in facts.runs.get(job, [])[:MAX_CHIPS]:
            below = [
                facts.names[c]
                for c in _closure([step], callees)[1:]
                if lane_of.get(c) == "batch"
            ]
            chips.append(
                {
                    "label": facts.names[step],
                    "ref": "f:" + step,
                    "calls": below[:MAX_CALLEES],
                }
            )
        d.node(
            "f:" + job,
            "batch",
            PROGRAMS,
            "job",
            facts.names[job],
            sub=_describe(f.get("d", "")),
            tag="Proc" if facts.kinds[job] == "proc" else "Job",
            chips=chips,
            more=max(0, len(facts.runs.get(job, [])) - MAX_CHIPS),
            ref="f:" + job,
        )


def _control_edges(
    d: _Diagram, facts: _Facts, draw: dict[str, list[str]], lane_of: dict[str, str]
) -> None:
    for source, calls in sorted(facts.calls.items()):
        for call in calls:
            target = "f:" + call.target
            if lane_of.get(call.target) == "batch":
                continue  # a chip on the job that runs it
            for a in draw.get(source, []):
                kind = "dynamic" if call.dynamic else "control"
                d.edge(a, target, kind, call.verb)
    for job, steps in facts.runs.items():
        for step in steps:
            if lane_of.get(step, "batch") != "batch":
                d.edge("f:" + job, "f:" + step, "control", "EXEC")


def _entry_nodes(
    d: _Diagram,
    graph: dict[str, Any],
    facts: _Facts,
    draw: dict[str, list[str]],
    roots: dict[str, set[str]],
) -> None:
    _route_nodes(d, graph, facts, draw)
    _screen_nodes(d, graph)
    _queue_nodes(d, facts, draw, roots)


def _route_nodes(
    d: _Diagram, graph: dict[str, Any], facts: _Facts, draw: dict[str, list[str]]
) -> None:
    for r in graph.get("routes", []):
        # a route's file is where the transaction is defined when its
        # program is not in the checkout (a DFHCSDUP job): nothing to start
        if facts.kinds.get(r.get("f", "")) != "program":
            continue
        targets = draw.get(r["f"], [])
        if not targets:
            continue
        node_id = f"tran:{r['p']}"
        lane = d.nodes[targets[0]]["lane"] if targets[0] in d.nodes else "cics"
        d.node(
            node_id,
            lane,
            ENTRY,
            "channel",
            str(r["p"]),
            sub="CICS transaction",
            tag="Transaction",
        )
        for t in targets:
            d.edge(node_id, t, "starts")


def _screen_nodes(d: _Diagram, graph: dict[str, Any]) -> None:
    for s in graph.get("screens", []):
        if not str(s.get("id", "")).startswith("screen:map:"):
            continue
        target = "f:" + str(s.get("file", ""))
        if target not in d.nodes:
            continue
        name = (
            str(s.get("url", "")).removeprefix("MAPSET ").strip() or str(s["id"])[11:]
        )
        d.node(
            str(s["id"]),
            d.nodes[target]["lane"],
            ENTRY,
            "channel",
            name,
            sub="3270 screen",
            tag="BMS map",
            ref=_bms_ref(graph, name),
        )
        d.edge(str(s["id"]), target, "starts", "3270")


def _queue_nodes(
    d: _Diagram, facts: _Facts, draw: dict[str, list[str]], roots: dict[str, set[str]]
) -> None:
    for p, ev in sorted(facts.evidence.items()):
        for node in draw.get(p, []):
            if node not in d.nodes:
                continue
            lane = d.nodes[node]["lane"]
            if "ims_online" in ev and p in roots["ims"]:
                d.node(
                    "queue:ims",
                    lane,
                    ENTRY,
                    "queue",
                    "IMS message queue",
                    sub="input messages",
                    tag="IMS TM",
                )
                d.edge("queue:ims", node, "messages", "GU")
            if "mq_get" in ev:
                qid = f"queue:mq-in:{lane}"
                d.node(
                    qid,
                    lane,
                    ENTRY,
                    "queue",
                    "MQ queues",
                    sub="messages in",
                    tag="IBM MQ",
                )
                d.edge(qid, node, "messages", "MQGET")
            if "mq_put" in ev:
                qid = f"queue:mq-out:{lane}"
                d.node(
                    qid,
                    lane,
                    OUT,
                    "queue",
                    "MQ queues",
                    sub="messages out",
                    tag="IBM MQ",
                )
                d.edge(node, qid, "messages", "MQPUT")


def _bms_ref(graph: dict[str, Any], name: str) -> str:
    for f in graph.get("files", []):
        if f.get("name") == name and str(f["p"]).lower().endswith(".bms"):
            return "f:" + str(f["p"])
    return ""


def _store_kind(node: dict[str, Any]) -> str:
    parent = str(node.get("parent") or "")
    if node.get("dataset"):
        return "files"
    if parent.startswith("ext.db2"):
        return "db2"
    if parent.startswith("ext.ims"):
        return "ims"
    if parent.startswith("ext.cics"):
        return "cics"
    return "files"


def _vsam_tag(name: str, facts: _Facts) -> str:
    for word in name.upper().split("."):
        if word in _VSAM_WORDS:
            return word
    return facts.org.get(name.upper(), "")


_LANE_ORDER = {"cics": 0, "ims": 1, "batch": 2}


def _store_nodes(
    d: _Diagram,
    graph: dict[str, Any],
    users: Mapping[str, Mapping[str, set[str]]],
    facts: _Facts,
    draw: dict[str, list[str]],
) -> None:
    ids = {n["id"]: n for n in graph.get("nodes", [])}
    programs = {p for p, k in facts.kinds.items() if k == "program"}
    for node_id, found in sorted(users.items()):
        node = ids.get(node_id)
        if node is None:
            continue
        reads = {x for p in found.get("read", ()) for x in draw.get(p, [])}
        writes = {x for p in found.get("write", ()) for x in draw.get(p, [])}
        uses = {x for p in found.get("use", ()) for x in draw.get(p, [])}
        drawn = [x for x in reads | writes | uses if x in d.nodes]
        if not drawn:
            continue
        lane = _store_lane(d, writes, reads | uses)
        kind, col, sub, tag = _store_place(node, found, facts, programs)
        d.node(
            "n:" + node_id,
            lane,
            col,
            "store",
            str(node["label"]),
            sub=sub,
            tag=tag,
            kind=kind,
            ref="n:" + node_id,
        )
        sid = "n:" + node_id
        both = found.get("read", set()) & found.get("write", set()) & programs
        updates = {x for p in both for x in draw.get(p, [])}
        for x in sorted(writes):
            d.edge(x, sid, "writes", "read · write" if x in updates else "")
        for x in sorted(reads - writes):
            d.edge(sid, x, "reads")
        for x in sorted(uses - reads - writes):
            d.edge(x, sid, "uses")


_STORE_WORDS = {
    "db2": ("DB2 table", "Table"),
    "ims": ("IMS database", "IMS DB"),
    "cics": ("CICS file", "CICS file"),
}


def _store_place(
    node: dict[str, Any],
    found: Mapping[str, set[str]],
    facts: _Facts,
    programs: set[str],
) -> tuple[str, int, str, str]:
    """A store's kind, column, sub-line and tag. A dataset nothing writes
    comes in; one programs write and none reads goes out."""
    kind = _store_kind(node)
    if kind in _STORE_WORDS:
        return (kind, DATA, *_STORE_WORDS[kind])
    name = str(node.get("dataset") or node["label"])
    tag = _vsam_tag(name, facts)
    col = DATA
    if not found.get("write"):
        col = ENTRY
    elif not (found.get("read", set()) & programs) and found["write"] & programs:
        col = OUT
    return ("vsam" if tag else kind, col, name, tag or "Dataset")


def _store_lane(d: _Diagram, writes: set[str], others: set[str]) -> str:
    for group in (writes, others):
        lanes = [d.nodes[x]["lane"] for x in group if x in d.nodes]
        if lanes:
            return str(min(lanes, key=lambda lane: _LANE_ORDER.get(lane, 9)))
    return "batch"


def _cics_files(d: _Diagram, scan: ScanData, facts: _Facts) -> int:
    """Tie each drawn CICS file to the dataset it opens: by its CSD
    definition (proven), else by a job's DD of the same name or the
    dataset's name without its first qualifier (not proven). Returns how
    many links are not proven."""
    defined = cics_datasets(scan, lambda s: s.strip().upper() or None)
    datasets = {
        str(n.get("sub", "")).upper(): nid
        for nid, n in d.nodes.items()
        if n["type"] == "store" and n.get("kind") in ("files", "vsam")
    }
    unproven = 0
    for nid, n in list(d.nodes.items()):
        if n.get("kind") != "cics":
            continue
        name = str(n["label"]).upper()
        if name in defined and defined[name] in datasets:
            d.edge(nid, datasets[defined[name]], "same", "DSNAME")
            n["sub"] = defined[name]
            continue
        n["sub"] = "CICS file · dataset not defined here"
        guess = _guess(name, datasets, facts)
        if guess:
            target, note = guess
            d.edge(nid, target, "unproven", "same file?", note)
            unproven += 1
    return unproven


def _guess(
    name: str, datasets: dict[str, str], facts: _Facts
) -> tuple[str, str] | None:
    for dsn, job in sorted(facts.dds.get(name, ())):
        if dsn in datasets:
            return datasets[dsn], (
                f"Job {job} opens {dsn} as DD {name}, the CICS file's name; "
                "no CSD DEFINE FILE in this checkout says which dataset it is."
            )
    for dsn, nid in sorted(datasets.items()):
        if "".join(dsn.split(".")[1:]) == name:
            return nid, (
                f"{dsn} without its first qualifier spells {name}; no CSD "
                "DEFINE FILE in this checkout says which dataset it is."
            )
    return None


def _outside_nodes(d: _Diagram, facts: _Facts) -> None:
    if facts.utilities:
        names = sorted(facts.utilities)
        shown = ", ".join(names[:4]) + (f" +{len(names) - 4}" if len(names) > 4 else "")
        d.node(
            "outside:utilities",
            "batch",
            OUT,
            "outside",
            "IBM utilities",
            sub=shown,
            tag="Not drawn",
        )
    for job, used in sorted(facts.transfers.items()):
        if "f:" + job not in d.nodes:
            continue
        d.node(
            "outside:transfer",
            "batch",
            OUT,
            "outside",
            "Other systems",
            sub="file transfer",
            tag="Transfer",
        )
        d.edge("f:" + job, "outside:transfer", "messages", ", ".join(sorted(used)))


def _copybooks(
    d: _Diagram,
    graph_files: dict[str, dict[str, Any]],
    facts: _Facts,
    draw: dict[str, list[str]],
) -> None:
    rows = []
    for copybook, includers in facts.copies.items():
        programs = {p for p in includers if any(x in d.nodes for x in draw.get(p, []))}
        if len(programs) >= 2 and facts.kinds.get(copybook) == "copybook":
            rows.append((copybook, programs))
    rows.sort(key=lambda r: (-len(r[1]), facts.names[r[0]]))
    for copybook, programs in rows[:MAX_COPYBOOKS]:
        nid = "f:" + copybook
        d.node(
            nid,
            "copy",
            PROGRAMS,
            "copybook",
            facts.names[copybook],
            sub=_describe(graph_files.get(copybook, {}).get("d", "")),
            tag=f"{len(programs)} programs",
            ref=nid,
        )
        for p in sorted(programs):
            for x in draw.get(p, []):
                d.edge(nid, x, "copy")


def _collapse(d: _Diagram, graph: dict[str, Any]) -> bool:
    """Shrink a crowded diagram: program and job nodes of a lane with over
    :data:`LANE_CAP` become one node per part of the map they sit in, a
    lane's entries over :data:`ENTRY_CAP` one node, and its stores past
    :data:`STORE_CAP` (the least connected) one "more" node."""
    if len(d.nodes) <= DENSE_NODES:
        return False
    boxes = {f["p"]: f.get("n", "") for f in graph.get("files", [])}
    labels = {n["id"]: n["label"] for n in graph.get("nodes", [])}
    remap: dict[str, str] = {}
    for lane, _title, _sub in LANES[:3]:
        _collapse_members(d, lane, boxes, labels, remap)
        _collapse_entries(d, lane, remap)
    _apply_remap(d, remap)
    for lane, _title, _sub in LANES[:3]:
        _cap_stores(d, lane)
    return True


def _collapse_members(
    d: _Diagram,
    lane: str,
    boxes: dict[str, str],
    labels: dict[str, str],
    remap: dict[str, str],
) -> None:
    members = [
        n
        for n in d.nodes.values()
        if n["lane"] == lane and n["type"] in ("program", "job")
    ]
    if len(members) <= LANE_CAP:
        return
    groups: dict[str, list[dict[str, Any]]] = defaultdict(list)
    for n in members:
        groups[boxes.get(str(n["id"])[2:], "") or "other"].append(n)
    for box, found in sorted(groups.items()):
        kind = found[0]["type"]
        nid = f"group:{lane}:{box}"
        word = "jobs" if kind == "job" else "programs"
        d.node(
            nid,
            lane,
            PROGRAMS,
            kind,
            labels.get(box, box),
            sub=f"{len(found)} {word}",
            tag="Group",
            ref="n:" + box if box in labels else "",
            members=sorted(str(n["label"]) for n in found)[:40],
        )
        for n in found:
            remap[str(n["id"])] = nid


def _collapse_entries(d: _Diagram, lane: str, remap: dict[str, str]) -> None:
    entries = [
        n for n in d.nodes.values() if n["lane"] == lane and n["type"] == "channel"
    ]
    if len(entries) <= ENTRY_CAP:
        return
    nid = f"channels:{lane}"
    d.node(
        nid,
        lane,
        ENTRY,
        "channel",
        f"{len(entries)} entry points",
        sub="transactions and screens",
        tag="Group",
    )
    for n in entries:
        remap[str(n["id"])] = nid


def _apply_remap(d: _Diagram, remap: dict[str, str]) -> None:
    edges = list(d.edges.values())
    for old in remap:
        d.nodes.pop(old, None)
    d.edges = {}
    for e in edges:
        d.edge(
            remap.get(e["from"], e["from"]),
            remap.get(e["to"], e["to"]),
            e["kind"],
            e.get("label", ""),
            e.get("note", ""),
        )


def _cap_stores(d: _Diagram, lane: str) -> None:
    stores = [n for n in d.nodes.values() if n["lane"] == lane and n["type"] == "store"]
    if len(stores) <= STORE_CAP:
        return
    degree: dict[str, int] = defaultdict(int)
    for a, b, _k in d.edges:
        degree[a] += 1
        degree[b] += 1
    stores.sort(key=lambda n: (-degree[n["id"]], n["label"]))
    dropped = {n["id"] for n in stores[STORE_CAP:]}
    for nid in dropped:
        d.nodes.pop(nid)
    d.edges = {
        k: e for k, e in d.edges.items() if k[0] not in dropped and k[1] not in dropped
    }
    d.node(
        f"more:{lane}",
        lane,
        DATA,
        "store",
        f"+{len(dropped)} more",
        sub="datasets and tables not drawn",
        tag="Not drawn",
    )


def _groups(d: _Diagram) -> list[dict[str, Any]]:
    """A box around stores of one kind in a lane's data column, when two or
    more share it."""
    found: dict[tuple[str, str], list[dict[str, Any]]] = defaultdict(list)
    for n in d.nodes.values():
        if n["type"] == "store" and n["col"] == DATA and n.get("kind"):
            found[(n["lane"], n["kind"])].append(n)
    out = []
    for (lane, kind), nodes in sorted(found.items()):
        if len(nodes) < 2:
            continue
        gid = f"grp:{lane}:{kind}"
        for n in nodes:
            n["group"] = gid
        out.append({"id": gid, "lane": lane, "label": _GROUP_LABEL.get(kind, kind)})
    return out


def build_diagram(
    graph: dict[str, Any],
    scan: ScanData,
    users: Mapping[str, Mapping[str, set[str]]],
    transfer_programs: frozenset[str] = frozenset(),
) -> dict[str, Any]:
    """``graph.architect.diagram``: ``lanes`` (only those with nodes, each
    ``id``, ``n``, ``title``, ``sub``, ``count``), ``columns``, ``nodes``
    (``id``, ``lane``, ``col``, ``type``, ``label`` and when known ``sub``,
    ``tag``, ``ref`` (the map item a click opens), ``loc``, ``chips``,
    ``group``, ``kind``), ``groups``, ``edges`` (``from``, ``to``,
    ``kind``, ``label``, ``note``), ``dense`` (crowded lanes collapsed)
    and ``facts`` (programs no lane reaches, drawn in the batch lane;
    links not proven). *users* is
    per store node id the member paths that ``read``, ``write`` or ``use``
    it (``modes._store_users``)."""
    facts = _facts(scan, transfer_programs)
    lane_of, roots = _lanes(graph, facts)
    loose = _loose(facts, lane_of)
    draw = _members(facts, lane_of, loose)
    graph_files = {f["p"]: f for f in graph.get("files", [])}
    d = _Diagram()
    _program_nodes(d, graph_files, facts, lane_of, roots, loose)
    _control_edges(d, facts, draw, lane_of)
    _entry_nodes(d, graph, facts, draw, roots)
    _store_nodes(d, graph, users, facts, draw)
    unproven = _cics_files(d, scan, facts)
    _outside_nodes(d, facts)
    _copybooks(d, graph_files, facts, draw)
    dense = _collapse(d, graph)
    groups = _groups(d)
    order = {lane: i for i, (lane, _t, _s) in enumerate(LANES)}
    nodes = sorted(
        d.nodes.values(), key=lambda n: (order[n["lane"]], n["col"], str(n["label"]))
    )
    counts: dict[str, int] = defaultdict(int)
    for n in nodes:
        counts[n["lane"]] += 1
    lanes: list[dict[str, Any]] = []
    for lane, title, sub in LANES:
        if counts[lane]:
            lanes.append(
                {
                    "id": lane,
                    "n": len(lanes) + 1,
                    "title": title,
                    "sub": sub,
                    "count": counts[lane],
                }
            )
    return {
        "lanes": lanes,
        "columns": list(COLUMNS),
        "nodes": nodes,
        "groups": groups,
        "edges": list(d.edges.values()),
        "dense": dense,
        "facts": {
            "unplaced": [facts.names[p] for p in loose],
            "unproven": unproven,
            "programs": {
                lane: sum(1 for p in lane_of.values() if p == lane)
                for lane in ("cics", "ims", "batch")
            },
        },
    }
