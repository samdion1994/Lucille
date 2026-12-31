"""The viewer's graph (``floorplan/graph@1``) built from a scan.

Every scanned file goes to one part. The top-level parts follow the file's
role (batch jobs, online definitions, programs, REXX execs, copybooks,
database definitions); a part with files in several directories gets one
child per directory, and a part whose files share one directory gets one
child per two-letter name prefix (the application code most mainframe
shops put at the start of a member name). Groups under three files go to
an "Other" child.

Connections become links between files (``f:<path>``) or from a file to an
outside part (``n:<id>``): DB2 tables, IMS databases, datasets, CICS files,
system programs and names the scan could not find in the repository. A
dataset one job or program writes and another reads becomes a ``data`` link
between the two. CICS transactions are the map's entry points (its routes),
each on the program it starts. The guided flows (journeys through the
screens, scheduled job chains, jobs step by step) come from ``flows.py``.
"""

from __future__ import annotations

import re
from collections import Counter, defaultdict
from collections.abc import Iterable
from dataclasses import dataclass, field
from datetime import UTC, datetime
from pathlib import Path, PurePosixPath
from typing import Any

from lucille import __version__
from lucille.jcl.api import gdg_reference
from lucille.workspace.floorplan.architecture import (
    Architecture,
    ArchitectureError,
    Descriptions,
    assign_files,
)
from lucille.workspace.floorplan.areas import (
    Area,
    business_areas,
    extend_areas_with_batch,
)
from lucille.workspace.floorplan.batch import (
    BatchModel,
    build_batch,
    job_text,
    split_dsn,
)
from lucille.workspace.floorplan.crud import build_crud
from lucille.workspace.floorplan.datasets import (
    build_datasets,
    cics_dataset,
    cics_datasets,
)
from lucille.workspace.floorplan.flows import build_all_flows
from lucille.workspace.floorplan.health import (
    LintFn,
    build_health,
    supplied_copies_only,
)
from lucille.workspace.floorplan.lineage import build_lineage
from lucille.workspace.floorplan.modes import build_architect, build_code, default_mode
from lucille.workspace.floorplan.nesting import Box, cap_boxes
from lucille.workspace.floorplan.online import screen_titles
from lucille.workspace.floorplan.purpose import purpose
from lucille.workspace.floorplan.rules import build_rules
from lucille.workspace.floorplan.scan_data import (
    ScanData,
    ScanFile,
    ScanLink,
    access_type,
    is_scratch,
)
from lucille.workspace.floorplan.screens import build_screens, mapsets

_RawNode = tuple[str, str | None, str, str, str, list[str]]

#: Children of a part under this many files go to its "Other" child.
MIN_GROUP = 3
#: A part with more files than this, all in one directory, is split by prefix.
SPLIT_OVER = 24
#: A dataset with more writer x reader pairs than this links nothing (a
#: shared work file would otherwise join every job to every other).
MAX_DATASET_PAIRS = 40


@dataclass(frozen=True)
class Part:
    """A top-level part: its id, label, viewer kind and summary."""

    id: str
    label: str
    kind: str
    summary: str


PARTS = {
    "batch": Part(
        "batch",
        "Batch jobs",
        "worker",
        "The JCL jobs and procedures that run programs in batch, step by step.",
    ),
    "online": Part(
        "online",
        "Transactions",
        "ui",
        "CICS definitions and BMS maps: the transactions people start and the "
        "screens they see.",
    ),
    "programs": Part(
        "programs",
        "Programs",
        "service",
        "The COBOL, PL/I and assembler programs that do the work.",
    ),
    "scripts": Part(
        "scripts", "REXX execs", "script", "REXX execs that drive TSO and batch work."
    ),
    "copybooks": Part(
        "copybooks",
        "Copybooks",
        "library",
        "Shared record layouts and code that programs COPY in.",
    ),
    "db2_databases": Part(
        "db2_databases",
        "DB2 databases",
        "data",
        "DB2 DDL definitions describing the tables and databases.",
    ),
    "ims_databases": Part(
        "ims_databases",
        "IMS databases",
        "data",
        "IMS DBD and PSB definitions describing the databases and segments.",
    ),
    "other": Part("other", "Other members", "config", "Members of no other kind."),
}

_PART_OF_KIND = {
    "job": "batch",
    "proc": "batch",
    "member": "batch",
    "bms": "online",
    "csd": "online",
    "imsgen": "online",
    "program": "programs",
    "exec": "scripts",
    "copybook": "copybooks",
    "ddl": "db2_databases",
    "dbd": "ims_databases",
    "psb": "ims_databases",
}

#: Outside parts: id -> (label, summary).
OUTSIDE = {
    "ext.db2": ("DB2 tables", "DB2 tables and views the programs use."),
    "ext.ims": (
        "Other IMS databases",
        "IMS databases and segments the programs use whose DBD is not here.",
    ),
    "ext.datasets": (
        "Datasets",
        "The datasets jobs and programs read and write.",
    ),
    "ext.cics": ("CICS files", "Files programs reach through CICS."),
    "ext.system": (
        "IBM and vendor programs",
        "Utilities and interface modules that IBM or a vendor ships (SORT, "
        "IDCAMS, DB2, IMS, MQ, CICS).",
    ),
    "ext.missing": (
        "Not in the repository",
        "Programs and copybooks named in the code that the scan did not find.",
    ),
}

_LANGUAGE = {
    "cobol": "COBOL",
    "pl1": "PL/I",
    "asm": "assembler",
    "rexx": "REXX",
    "jcl": "JCL",
    "defs": "definition",
}
_KIND_WORD = {
    "program": "program",
    "copybook": "copybook",
    "job": "job",
    "proc": "procedure",
    "member": "JCL member",
    "exec": "exec",
    "bms": "BMS map",
    "csd": "CICS CSD member",
    "imsgen": "IMS system definition",
    "ddl": "DB2 DDL",
    "dbd": "IMS DBD",
    "psb": "IMS PSB",
}

_CALLS = {"calls", "executes"}
_INCLUDES = {"includes"}
_DATA_TARGETS = {
    "table": "ext.db2",
    "view": "ext.db2",
    "ims_segment": "ext.ims",
    "database": "ext.db2",
    "dataset": "ext.datasets",
    "cics_file": "ext.cics",
}
_WRITES = {"creates_dataset", "COBOL_DATASET_WRITES"}
_READS = {"depends_on_dataset", "COBOL_DATASET_READS"}
#: Outside parts whose stores get a card each.
_STORE_PARTS = {"ext.datasets", "ext.db2", "ext.ims", "ext.cics"}
#: Store cards one box holds before they are grouped (by qualifier).
MAX_STORES_PER_BOX = 40
_SLUG = re.compile(r"[^A-Za-z0-9_.-]+")


@dataclass
class _Link:
    a: str
    b: str
    k: str
    w: int = 0
    names: list[str] = field(default_factory=list)
    labels: list[str] = field(default_factory=list)
    #: A writer-to-reader link: *a* writes a dataset *b* reads.
    handoff: bool = False

    def as_json(self) -> dict[str, Any]:
        out: dict[str, Any] = {"a": self.a, "b": self.b, "k": self.k, "w": self.w}
        if self.names:
            out["names"] = self.names
        if self.labels:
            out["labels"] = self.labels
        if self.handoff:
            out["handoff"] = True
        return out


class _Links:
    """Links keyed by (from, to, kind, handoff), weights summed: a dataset
    handoff never merges into a direct link between the same two files."""

    def __init__(self) -> None:
        self._by_key: dict[tuple[str, str, str, bool], _Link] = {}

    def add(
        self,
        a: str,
        b: str,
        k: str,
        name: str = "",
        label: str = "",
        handoff: bool = False,
    ) -> None:
        if a == b:
            return
        link = self._by_key.setdefault(
            (a, b, k, handoff), _Link(a, b, k, handoff=handoff)
        )
        link.w += 1
        if name and name not in link.names and len(link.names) < 40:
            link.names.append(name)
        if label and label not in link.labels and len(link.labels) < 40:
            link.labels.append(label)

    def ends(self) -> set[str]:
        return {end for link in self._by_key.values() for end in (link.a, link.b)}

    def as_json(self) -> list[dict[str, Any]]:
        return [link.as_json() for link in self._by_key.values()]


def part_of(file: ScanFile) -> str:
    """The top-level part id a file belongs to."""
    if file.kind == "program" and file.language == "rexx":
        return "scripts"
    return _PART_OF_KIND.get(file.kind, "other")


def _slug(text: str) -> str:
    return _SLUG.sub("_", text).strip("_") or "_"


def _children(part: str, files: list[ScanFile]) -> dict[str, tuple[str, list[str]]]:
    """``{child id: (label, paths)}`` for one part's files; empty when the
    part needs no children."""
    dirs = Counter(str(PurePosixPath(f.path).parent) for f in files)
    if len(dirs) > 1:
        groups = defaultdict(list)
        for f in files:
            groups[str(PurePosixPath(f.path).parent)].append(f)
        names = _unique_suffixes(list(groups))
        labelled = {d: (names[d], fs) for d, fs in groups.items()}
    elif len(files) > SPLIT_OVER:
        groups = defaultdict(list)
        for f in files:
            groups[f.name[:2].upper()].append(f)
        labelled = {p: (f"{p}* members", fs) for p, fs in groups.items()}
    else:
        return {}
    return _merge_small(part, labelled)


def _unique_suffixes(dirs: list[str]) -> dict[str, str]:
    """Each directory's shortest trailing path that no other directory in
    *dirs* ends with (``a/cobol`` and ``b/cobol`` stay apart)."""
    parts = {d: PurePosixPath(d).parts or (d,) for d in dirs}
    out: dict[str, str] = {}
    for d, segs in parts.items():
        for n in range(1, len(segs) + 1):
            tail = segs[-n:]
            if all(o == d or parts[o][-n:] != tail for o in parts):
                break
        out[d] = "/".join(tail)
    return out


def _merge_small(
    part: str, labelled: dict[str, tuple[str, list[ScanFile]]]
) -> dict[str, tuple[str, list[str]]]:
    out: dict[str, tuple[str, list[str]]] = {}
    other: list[str] = []
    taken = {f"{part}.other"}  # kept for the small groups
    for key in sorted(labelled):
        label, fs = labelled[key]
        if len(fs) < MIN_GROUP:
            other.extend(f.path for f in fs)
        else:
            out[unique_id(f"{part}.{_slug(key)}", taken)] = (
                label,
                [f.path for f in fs],
            )
    if other:
        out[f"{part}.other"] = ("Other", other)
    return out if len(out) > 1 else {}


def unique_id(base: str, taken: set[str]) -> str:
    """*base*, or *base* with the first free ``-2``, ``-3``... suffix; the
    id returned is added to *taken*."""
    found, n = base, 1
    while found in taken:
        n += 1
        found = f"{base}-{n}"
    taken.add(found)
    return found


def _count_lines(root: Path, path: str) -> int:
    from lucille.core.lines import split_source_lines
    from lucille.core.source_io import decode_source, detect_encoding, is_ebcdic_codec

    try:
        data = (root / path).read_bytes()
    except OSError:
        return 0
    if not data:
        return 0
    encoding = detect_encoding(data)
    if encoding == "utf-16" or is_ebcdic_codec(encoding):
        return len(split_source_lines(decode_source(data, encoding=encoding)))
    return data.count(b"\n")


def _outside_part(link: ScanLink) -> tuple[str, str] | None:
    """The outside part a link that reaches no scanned file goes to, and the
    viewer link kind; None for rows the map leaves out (a COBOL FD, a
    cursor, an SQL statement, an entry point)."""
    if link.resolution == "system":
        return "ext.system", "call"
    if link.resolution == "unresolved" and link.target_kind in ("program", "copybook"):
        return "ext.missing", "import" if link.type in _INCLUDES else "call"
    if link.target_kind == "database" and link.detail.get("tables"):
        return None  # a DB2 schema qualifier: its tables are drawn instead
    outside = _DATA_TARGETS.get(link.target_kind)
    return (outside, "data") if outside else None


def _defines(link: ScanLink, source: ScanFile) -> bool:
    """A job's in-stream DFHCSDUP definition (a transaction and its program,
    a CICS file and its dataset): nothing the job runs or opens."""
    return (
        source.kind != "csd"
        and link.detail.get("definition") == "CSD"
        and link.source_kind in ("transaction", "cics_file")
    )


def _dataset(name: str) -> str | None:
    """A dataset name with any GDG generation removed; None for a
    temporary (``&&``) dataset or a blank name."""
    clean = name.strip().upper()
    ref = gdg_reference(clean)
    if ref is not None:
        clean = ref.base
    return None if not clean or clean.startswith("&") else clean


def _collect_gdg(
    scan: ScanData, by_id: dict[int, ScanFile]
) -> dict[str, dict[str, Any]]:
    """GDG base name -> attributes from IDCAMS/IEHPROGM definitions or ``{}``
    when only referenced by generation. First definition by ``(path, line)``
    wins."""
    defs: list[tuple[str, int, str, dict[str, Any]]] = []
    seen_gen: set[str] = set()
    for link in scan.links:
        if link.target_kind != "dataset":
            continue
        source = by_id.get(link.source_id)
        if link.type == "names_dataset" and isinstance(link.detail.get("gdg"), dict):
            base = _dataset(link.target_name)
            if base and source is not None:
                info = dict(link.detail["gdg"])
                info["defined_in"] = source.path
                info["line"] = link.line
                defs.append((source.path, link.line or 0, base, info))
            continue
        ref = gdg_reference(link.target_name)
        if link.detail.get("generation") or ref is not None:
            base = str(
                link.detail.get("gdg_base")
                or (ref.base if ref is not None else _dataset(link.target_name) or "")
            )
            if base and not base.startswith("&"):
                seen_gen.add(base)
    out: dict[str, dict[str, Any]] = {}
    for _, _, base, info in sorted(defs, key=lambda item: (item[0], item[1], item[2])):
        out.setdefault(base, info)
    for base in sorted(seen_gen):
        out.setdefault(base, {})
    return out


@dataclass
class _Builder:
    scan: ScanData
    root: Path
    by_id: dict[int, ScanFile] = field(default_factory=dict)
    links: _Links = field(default_factory=_Links)
    #: Outside data part -> {store name: its node id}: each dataset, table
    #: or IMS database is a card of its own inside its part.
    stores: dict[str, dict[str, str]] = field(default_factory=dict)
    #: Every store node id given so far.
    taken: set[str] = field(default_factory=set)

    def __post_init__(self) -> None:
        self.by_id = {f.id: f for f in self.scan.files}

    def store(self, part: str, name: str) -> str:
        """The node reference of store *name* in outside part *part* (the
        part itself for a name with nothing to show)."""
        if part == "ext.datasets":  # a library or member is no data store
            parsed = split_dsn(name)
            clean = parsed[0] if parsed else ""
        else:
            clean = name.strip().upper()
        if not clean or part not in _STORE_PARTS:
            return f"n:{part}"
        found = self.stores.setdefault(part, {})
        if clean not in found:
            found[clean] = unique_id(f"{part}.{_slug(clean)}", self.taken)
        return f"n:{found[clean]}"

    def file_links(self) -> None:
        files = cics_datasets(self.scan, _dataset)
        for link in self.scan.links:
            source = self.by_id.get(link.source_id)
            if source is None:
                continue
            target = self.by_id.get(link.target_id) if link.target_id else None
            a = f"f:{source.path}"
            if _defines(link, source):
                if target is not None:  # a job's DFHCSDUP input defines it
                    self.links.add(a, f"f:{target.path}", "config", link.target_name)
                continue
            online = cics_dataset(link, files)
            if online is not None:  # through the CICS file to its dataset
                self.links.add(a, self.store("ext.datasets", online), "data", online)
                continue
            if target is not None and link.type in _CALLS | _INCLUDES:
                kind = "import" if link.type in _INCLUDES else "call"
                self.links.add(a, f"f:{target.path}", kind, name=link.target_name)
                continue
            if target is not None and link.target_kind in _DATA_TARGETS:
                self.links.add(a, f"f:{target.path}", "data", name=link.target_name)
                continue
            outside = _outside_part(link)
            if outside is not None:
                part, kind = outside
                b = (
                    self.store(part, link.target_name)
                    if kind == "data"
                    else f"n:{part}"
                )
                self.links.add(a, b, kind, name=link.target_name)

    def dataset_links(self, model: BatchModel) -> None:
        """``data`` links from what writes a dataset to what reads it; between
        two jobs only the handoffs *model* found (no GDG generation a job
        reads back, no sample job, no update in place)."""
        jobs = set(model.jobs)
        handoffs = {(h.writer, h.reader, h.dataset) for h in model.handoffs}
        writers: dict[str, set[str]] = defaultdict(set)
        readers: dict[str, set[str]] = defaultdict(set)
        for link in self.scan.links:
            source = self.by_id.get(link.source_id)
            name = _dataset(link.target_name) if link.target_kind == "dataset" else None
            # a PROC never runs by itself (the calling job carries any handoff);
            # a CSD DEFINE FILE names its dataset without opening it;
            # a scratch DD (DISP=NEW / omitted DISP / unkept PASS) dies in-job
            if (
                source is None
                or source.kind == "proc"
                or name is None
                or link.detail.get("definition") == "CSD"
                or is_scratch(link)
            ):
                continue
            if access_type(link) in _WRITES:
                writers[name].add(source.path)
            elif link.type in _READS:
                readers[name].add(source.path)
        for name in sorted(writers.keys() & readers.keys()):
            if len(writers[name]) * len(readers[name]) > MAX_DATASET_PAIRS:
                continue  # counted before the pairs are made
            pairs = [
                (w, r) for w in sorted(writers[name]) for r in sorted(readers[name])
            ]
            for w, r in pairs:
                if {w, r} <= jobs and (w, r, name) not in handoffs:
                    continue
                self.links.add(
                    f"f:{w}", f"f:{r}", "data", name=name, label=name, handoff=True
                )


@dataclass
class _Words:
    """What the map can say about members in plain words: each one's header
    comment (``purpose.py``), screen heading and, for jobs, what it does."""

    purposes: dict[str, str] = field(default_factory=dict)
    titles: dict[str, str] = field(default_factory=dict)
    jobs: dict[str, str] = field(default_factory=dict)
    #: Members read in full but for IBM-supplied or generated copybooks.
    fine: set[int] = field(default_factory=set)

    def about(self, path: str) -> str:
        """The screen heading or header comment of *path*, '' when neither."""
        return self.titles.get(path) or self.purposes.get(path, "")


def _words(scan: ScanData, root: Path, model: BatchModel) -> _Words:
    found = _Words(fine=supplied_copies_only(scan))
    for f in scan.files:
        if f.kind in ("program", "job", "proc", "copybook", "exec", "member"):
            text = purpose(root, f.path, _COMMENTS.get(f.language, f.language), f.name)
            if text:
                found.purposes[f.path] = text
    found.titles = screen_titles(scan, root, mapsets(scan, root))
    found.jobs = {path: job_text(model, job) for path, job in model.jobs.items()}
    return found


#: The comment syntax each scan language uses (``purpose.py``).
_COMMENTS = {"cobol": "cobol", "jcl": "jcl", "asm": "asm", "pl1": "pl1"}


def _kind_words(file: ScanFile) -> str:
    words = _KIND_WORD.get(file.kind, file.kind)
    language = _LANGUAGE.get(file.language, file.language)
    first = f"{language} {words}" if file.language not in ("defs", "jcl") else words
    return first[:1].upper() + first[1:]


def _describe(file: ScanFile, out_links: Counter[str], words: _Words) -> str:
    """The card text: what the member is and does, in its own words when
    its header comment or screen says; else what it connects to."""
    kind = _kind_words(file)
    title = words.titles.get(file.path)
    said = words.purposes.get(file.path, "").rstrip(".")
    if file.kind == "bms" and title:
        text = f"{kind} of the “{title}” screen."
    elif title:
        text = f"{kind} behind the “{title}” screen" + (f": {said}." if said else ".")
    elif said:
        text = f"{kind}: {said}."
    elif file.path in words.jobs:  # no comment: what its steps do says it
        text = f"{kind} that {words.jobs[file.path]}."
    else:
        return _summarize(file, out_links, file.id in words.fine)
    if said and file.path in words.jobs:
        text += f" It {words.jobs[file.path]}."
    if file.parse_status != "ok" and file.id not in words.fine:
        text += f" Parse status: {file.parse_status}."
    return text


_NO_STATS: dict[str, Any] = {"files": 0, "loc": 0, "langs": {}, "repos": ["."]}
_STORE_WORD = {
    "ext.datasets": "Dataset",
    "ext.db2": "DB2 table or subsystem",
    "ext.ims": "IMS database or segment",
    "ext.cics": "CICS file",
}


def _store_summary(
    part: str, name: str, users: list[str], gdg_info: dict[str, Any] | None
) -> str:
    more = f" and {len(users) - 4} more" if len(users) > 4 else ""
    who = ", ".join(users[:4]) + more
    used = f" Used by {who}." if who else ""
    if part == "ext.datasets" and gdg_info is not None:
        limit = gdg_info.get("limit")
        head = (
            f"Generation data group (GDG), LIMIT {limit}."
            if limit is not None
            else "Generation data group (GDG)."
        )
        return f"{head} {name}.{used}"
    return f"{_STORE_WORD[part]} {name}.{used}"


def _store_nodes(
    part: str,
    builder: _Builder,
    model: BatchModel,
    gdg: dict[str, dict[str, Any]] | None = None,
) -> list[dict[str, Any]]:
    """A card per store of outside part *part*, saying who reads and who
    changes it; grouped by qualifier when there are many."""
    found = builder.stores.get(part, {})
    if not found:
        return []
    readers: dict[str, set[str]] = defaultdict(set)
    for row in builder.links.as_json():
        if row["b"].startswith(f"n:{part}.") and row["a"].startswith("f:"):
            readers[row["b"][2:]].add(PurePosixPath(row["a"][2:]).stem.upper())
    groups = _store_groups(part, found, model)
    out = []
    taken = set(found.values())
    for label, names in groups.items():
        parent = part
        if len(groups) > 1:
            parent = unique_id(f"{part}.g.{_slug(label)}", taken)
            out.append(
                _node(
                    parent,
                    part,
                    label,
                    "external",
                    f"{len(names)} stores.",
                    dict(_NO_STATS),
                )
            )
        for name in names:
            node_id = found[name]
            users = sorted(readers.get(node_id, ()))
            gdg_info = gdg.get(name) if (part == "ext.datasets" and gdg) else None
            summary = _store_summary(part, name, users, gdg_info)
            node = _node(
                node_id, parent, model.short(name), "external", summary, dict(_NO_STATS)
            )
            if part == "ext.datasets":
                node["dataset"] = name
                if gdg_info is not None:
                    node["gdg"] = gdg_info
            out.append(node)
    return out


def _store_groups(
    part: str, found: dict[str, str], model: BatchModel
) -> dict[str, list[str]]:
    """Store names by box: one box when few, else by the first qualifier
    after the ones most names share (``ACCTDATA``, ``CARDDATA``), small
    groups together in "Other"."""
    names = sorted(found)
    if len(names) <= MAX_STORES_PER_BOX:
        return {"": names}
    by: dict[str, list[str]] = defaultdict(list)
    for name in names:
        short = model.short(name) if part == "ext.datasets" else name
        by[re.split(r"[._]", short, maxsplit=1)[0] or short].append(name)
    out: dict[str, list[str]] = {}
    other: list[str] = []
    for key in sorted(by):
        if len(by[key]) >= MIN_GROUP:
            out[key] = by[key]
        else:
            other.extend(by[key])
    if other:
        out["Other"] = other
    if len(out) <= 1:
        out = {"": names}
    # no box over MAX_STORES_PER_BOX cards (ELK takes minutes on hundreds)
    capped: dict[str, list[str]] = {}
    for key, held in out.items():
        if len(held) <= MAX_STORES_PER_BOX:
            capped[key or "Datasets"] = held
            continue
        for i in range(0, len(held), MAX_STORES_PER_BOX):
            cut = held[i : i + MAX_STORES_PER_BOX]
            capped[f"{key} {cut[0]} – {cut[-1]}".strip()] = cut
    return capped


def _summarize(file: ScanFile, out_links: Counter[str], fine: bool = False) -> str:
    parts = [_kind_words(file) + "."]
    uses = [
        f"{n} {what}"
        for what, n in (
            ("calls", out_links["call"]),
            ("includes", out_links["import"]),
            ("data links", out_links["data"]),
        )
        if n
    ]
    if uses:
        parts.append("Connections out: " + ", ".join(uses) + ".")
    if file.parse_status != "ok" and not fine:
        parts.append(f"Parse status: {file.parse_status}.")
    return " ".join(parts)


def _symbols(file: ScanFile, links: Iterable[ScanLink]) -> list[list[Any]]:
    """Job steps (with the program each runs) and program entry points."""
    out: list[list[Any]] = []
    seen: set[str] = set()
    for link in links:
        if link.type == "executes" and file.language == "jcl":
            step = str(link.detail.get("step") or link.target_name)
            name, doc = step, f"runs {link.target_name}"
        elif link.type == "subroutine":
            name, doc = link.target_name, "entry point"
        else:
            continue
        if name not in seen:
            seen.add(name)
            out.append([name, "function", link.line or 0, 0, doc])
    return out


#: A header comment short enough to name a transaction by.
_SHORT_NAME = 48


def _route(
    link: ScanLink,
    on: ScanFile,
    words: _Words | None = None,
    defined_in: ScanFile | None = None,
) -> dict[str, Any]:
    tran = link.source_name
    about = words.about(on.path) if words and on.kind == "program" else ""
    named = about if about and len(about) <= _SHORT_NAME else ""
    # ``l`` is a line of ``f``: the definition's line only when the route
    # sits on the member defining it; on the program, its top. ``def``
    # points at the DEFINE TRANSACTION.
    own = defined_in is None or defined_in.path == on.path
    route: dict[str, Any] = {
        "f": on.path,
        "m": "TRAN",
        "p": tran,
        "l": (link.line or 0) if own else 1,
        "h": link.target_name,
        "name": f"{named} ({tran})" if named else f"Transaction {tran}",
        "d": f"CICS transaction {tran} starts program {link.target_name}"
        + (f": {about}." if about else "."),
        "auto": not about,
    }
    if not own and defined_in is not None:
        route["def"] = {"f": defined_in.path, "l": link.line or 0}
    return route


def _routes(builder: _Builder, words: _Words | None = None) -> list[dict[str, Any]]:
    """CICS transactions, each on the program it starts (or on the member
    defining it when the program is not in the repository): those of CSD
    members, then those a job's in-stream DFHCSDUP input defines that no CSD
    member defines with the same program."""
    csd: list[dict[str, Any]] = []
    jobs: list[dict[str, Any]] = []
    for link in builder.scan.links:
        source = builder.by_id.get(link.source_id)
        if source is None or link.type != "executes":
            continue
        if source.kind != "csd" and link.source_kind != "transaction":
            continue
        target = builder.by_id.get(link.target_id) if link.target_id else None
        route = _route(link, target or source, words, source)
        (csd if source.kind == "csd" else jobs).append(route)
    seen = {(r["p"], r["h"]) for r in csd}
    for route in jobs:
        if (route["p"], route["h"]) not in seen:
            seen.add((route["p"], route["h"]))
            csd.append(route)
    return csd


def _node(
    node_id: str,
    parent: str | None,
    label: str,
    kind: str,
    summary: str,
    stats: dict[str, Any],
) -> dict[str, Any]:
    return {
        "id": node_id,
        "parent": parent,
        "label": label,
        "kind": kind,
        "summary": summary,
        "details": "",
        "tags": [],
        "paths": [],
        "packages": [],
        "hosts": [],
        "stats": stats,
    }


def _stats(
    paths: list[str], loc: dict[str, int], lang: dict[str, str]
) -> dict[str, Any]:
    langs: Counter[str] = Counter()
    for p in paths:
        langs[lang[p]] += loc[p]
    return {
        "files": len(paths),
        "loc": sum(loc[p] for p in paths),
        "langs": dict(langs),
        "repos": ["."],
    }


def _assign(
    files: list[ScanFile], areas: list[Area] | None = None
) -> tuple[dict[str, str], list[_RawNode]]:
    """Each file's owning node, and every node as (id, parent, label, kind,
    summary, paths under it): the business *areas* first, then a part per
    kind of member for the rest."""
    owner: dict[str, str] = {}
    nodes: list[_RawNode] = []
    for area in areas or []:
        nodes.append((area.id, None, area.label, "ui", area.summary, area.paths))
        owner.update((p, area.id) for p in area.paths)
    by_part: dict[str, list[ScanFile]] = defaultdict(list)
    for f in files:
        if f.path not in owner:
            by_part[part_of(f)].append(f)
    for part_id in PARTS:
        all_members = [f for f in files if part_of(f) == part_id]
        members = by_part.get(part_id)
        if not members and not (areas and all_members):
            continue
        part = PARTS[part_id]
        paths = [f.path for f in (members or [])]
        nodes.append((part.id, None, part.label, part.kind, part.summary, paths))
        owner.update((p, part.id) for p in paths)
        for child, (label, child_paths) in _children(part_id, members or []).items():
            summary = f"{len(child_paths)} members of {part.label.lower()}."
            nodes.append((child, part.id, label, "feature", summary, child_paths))
            owner.update((p, child) for p in child_paths)
    boxes = cap_boxes([Box(*n) for n in nodes], owner)
    return owner, [(b.id, b.parent, b.label, b.kind, b.summary, b.paths) for b in boxes]


def _assign_arch(
    arch: Architecture, files: list[ScanFile], warnings: list[str]
) -> tuple[dict[str, str], list[_RawNode]]:
    """As :func:`_assign`, from ``architecture.json``'s nodes."""
    owner, found = assign_files(arch, [f.path for f in files])
    warnings.extend(found)
    under: dict[str, list[str]] = defaultdict(list)
    parent_of = {n.id: n.parent for n in arch.nodes}
    for path, node_id in owner.items():
        current: str | None = node_id
        while current is not None:
            under[current].append(path)
            current = parent_of.get(current)
    nodes: list[_RawNode] = [
        (n.id, n.parent, n.label, n.kind, n.summary, under[n.id]) for n in arch.nodes
    ]
    if under["unassigned"]:
        count = len(under["unassigned"])
        warnings.append(
            f"{count} of {len(files)} files are unassigned: add paths globs for them"
        )
        nodes.append(
            (
                "unassigned",
                None,
                "Unassigned",
                "misc",
                "Files no part claims. Add paths globs in architecture.json.",
                under["unassigned"],
            )
        )
    return owner, nodes


def _ref(ref: str, ids: set[str], paths: set[str], routes: dict[str, int]) -> str:
    """A node id, file path or ``TRAN <id>`` as the viewer's reference;
    raises ArchitectureError naming *ref* when it is none of them."""
    if ref in ids:
        return f"n:{ref}"
    if ref in paths:
        return f"f:{ref}"
    if ref in routes:
        return f"r:{routes[ref]}"
    raise ArchitectureError(
        f'"{ref}" is not a node id, a scanned file or a transaction'
    )


def _apply_arch(graph: dict[str, Any], arch: Architecture, builder: _Builder) -> None:
    """``architecture.json``'s project, audience, edges, flows and tour."""
    ids = {n["id"] for n in graph["nodes"]}
    paths = {f["p"] for f in graph["files"]}
    routes = {f"TRAN {r['p']}": i for i, r in enumerate(graph["routes"])}
    problems: list[str] = []

    def ref(value: str, where: str) -> str:
        try:
            return _ref(value, ids, paths, routes)
        except ArchitectureError as exc:
            problems.append(f"{where}: {exc}")
            return ""

    for i, edge in enumerate(arch.edges):
        a, b = ref(edge["from"], f"edges[{i}].from"), ref(edge["to"], f"edges[{i}].to")
        if a and b:
            builder.links.add(a, b, edge["kind"], label=edge["label"])
    flows = [
        {
            **flow,
            "steps": [
                {"ref": ref(s["node"], f"flows[{i}].steps[{j}]"), "note": s["note"]}
                for j, s in enumerate(flow["steps"])
            ],
        }
        for i, flow in enumerate(arch.flows)
    ]
    tour = [
        {"ref": ref(s["node"], f"tour[{i}]"), "title": s["title"], "note": s["note"]}
        for i, s in enumerate(arch.tour)
    ]
    if problems:
        raise ArchitectureError("\n".join(problems))
    graph["links"] = builder.links.as_json()
    graph["project"] = {**graph["project"], **arch.project}
    graph["meta"]["audience"] = arch.audience
    if flows:
        graph["flows"] = flows
    if tour:
        graph["tour"] = tour


def _apply_descriptions(graph: dict[str, Any], found: Descriptions) -> None:
    for entry in graph["files"]:
        desc = found.files.get(entry["p"])
        if desc:
            entry["name"] = desc["name"] or entry["name"]
            entry["d"] = desc["d"]
            entry.pop("auto", None)
    for route in graph["routes"]:
        desc = found.routes.get(f"TRAN {route['p']}")
        if desc:
            route["name"] = desc["name"] or route["name"]
            route["d"] = desc["d"]
            route.pop("auto", None)


def _what_it_does(graph: dict[str, Any], files: list[ScanFile]) -> str:
    """The project's summary in an analyst's words: its screens, business
    areas and batch jobs."""
    areas = [n["label"] for n in graph["nodes"] if n["id"].startswith("area.")]
    screens = len(graph.get("screens", [])) or sum(
        1 for r in graph["routes"] if r["m"] == "TRAN"
    )
    jobs = sum(1 for f in files if f.kind == "job")
    parts = []
    if screens:
        parts.append(f"{screens} screen{'s' if screens != 1 else ''}")
    if jobs:
        parts.append(f"{jobs} batch job{'s' if jobs != 1 else ''}")
    said = " and ".join(parts) or "No screens or jobs"
    if not areas:
        return f"{said}, mapped from a lu scan. {graph['project']['summary']}"
    listed = ", ".join(areas[:-1]) + f" and {areas[-1]}" if len(areas) > 1 else areas[0]
    return (
        f"{said}. The work falls into {len(areas)} business areas: {listed}. "
        "Each box on this first screen is a business area; the data stores they "
        "read and update sit beside them."
    )


def _project(scan: ScanData, files: list[ScanFile]) -> dict[str, Any]:
    kinds = Counter(_KIND_WORD.get(f.kind, f.kind) for f in files)
    listed = ", ".join(
        f"{n} {k}{'' if n == 1 else 's'}" for k, n in kinds.most_common()
    )
    name = Path(scan.repo_root).name or "repository"
    jobs = [f.path for f in files if f.kind == "job"]
    return {
        "name": name,
        "summary": f"{listed or 'No members'}, mapped from a lu scan.",
        "entrypoints": jobs[:10],
    }


def _add_tech_stats(
    nodes: list[dict[str, Any]],
    files: list[ScanFile],
    loc: dict[str, int],
    lang: dict[str, str],
) -> None:
    """Attach ``techStats`` to technical nodes whose files moved to areas."""
    tech_paths: dict[str, list[str]] = defaultdict(list)
    for f in files:
        tech_paths[part_of(f)].append(f.path)
    for node in nodes:
        all_paths = tech_paths.get(node["id"])
        if all_paths and len(all_paths) != node["stats"]["files"]:
            node["techStats"] = _stats(all_paths, loc, lang)


def build_graph(
    scan: ScanData,
    root: Path | None = None,
    arch: Architecture | None = None,
    descriptions: Descriptions | None = None,
    warnings: list[str] | None = None,
    lint: LintFn | None = None,
    datasets: bool = True,
    mode: str | None = None,
) -> dict[str, Any]:
    """The viewer's graph for *scan*; *root* (default: the scanned
    repository) is where line counts are read. *arch* replaces the parts by
    kind and *descriptions* the generated names; problems in either raise
    ArchitectureError, and what is only worth a look goes to *warnings*.
    *lint* (``health.cobol_lint``) adds lint findings to the Health panel;
    *datasets* reads each dataset's record layout (``datasets.py``); *mode*
    is the one the map opens in (``modes.py``; default: from *arch*'s
    audience, else analyst). Business rules and complexity come from the
    scan's tables (``rules.py``)."""
    base = root or Path(scan.repo_root)
    notes = warnings if warnings is not None else []
    builder = _Builder(scan, base)
    builder.file_links()
    model = build_batch(scan, base)
    builder.dataset_links(model)
    _add_bms_links(builder, scan, base)
    words = _words(scan, base, model)
    if arch is None:
        owner, raw_nodes = _assign(scan.files, _areas(scan, base, builder, words))
    else:
        owner, raw_nodes = _assign_arch(arch, scan.files, notes)
    loc = {f.path: _count_lines(base, f.path) for f in scan.files}
    lang = {f.path: _LANGUAGE.get(f.language, f.language) for f in scan.files}
    nodes = [
        _node(i, parent, label, kind, summary, _stats(paths, loc, lang))
        for i, parent, label, kind, summary, paths in raw_nodes
    ]
    if arch is None:
        _add_tech_stats(nodes, scan.files, loc, lang)
    gdg = _collect_gdg(scan, builder.by_id)
    used = builder.links.ends()
    for ext_id, (label, summary) in OUTSIDE.items():
        if f"n:{ext_id}" in used or builder.stores.get(ext_id):
            nodes.append(
                _node(ext_id, None, label, "external", summary, _stats([], loc, lang))
            )
            nodes += _store_nodes(ext_id, builder, model, gdg)
    meta = _meta(scan, base, len(scan.files), sum(loc.values()))
    meta["counts"]["unassigned"] = sum(1 for o in owner.values() if o == "unassigned")
    routes = _routes(builder, words)
    flows, more_flows, moves = build_all_flows(
        scan, base, routes, model, words.purposes
    )
    graph: dict[str, Any] = {
        "schema": "floorplan/graph@1",
        "meta": meta,
        "project": _project(scan, scan.files),
        "nodes": nodes,
        "files": _files(builder, owner, loc, lang, words),
        "routes": routes,
        "links": builder.links.as_json(),
        "flows": flows,
        "more_flows": more_flows,
    }
    _add_flow_data(graph)
    if arch is not None:
        _apply_arch(graph, arch, builder)
    if descriptions is not None:
        _apply_descriptions(graph, descriptions)
    _attach_runtime_stats(graph, scan)
    graph["health"] = build_health(scan, base, lint, graph=graph)
    graph["screens"] = build_screens(
        graph, scan, base, moves, words.titles, words.purposes
    )
    if arch is None or not arch.project.get("summary"):
        graph["project"]["summary"] = _what_it_does(graph, scan.files)
    if arch is None or not arch.tour:
        graph["tour"] = _tour(graph)
    if datasets:
        graph["datasets"] = build_datasets(
            scan, base, builder.by_id, _dataset, notes, gdg=gdg
        )
    graph["meta"]["mode"] = default_mode(mode, arch.audience if arch else None)
    # whether ``build --mode`` chose it, so a refresh keeps it (and a mode
    # the audience implied follows a later audience change)
    graph["meta"]["modeChosen"] = default_mode(mode) == mode
    graph["code"] = build_code(scan)
    graph["devres"] = _devres(scan, base)
    graph["rules"], complexity = build_rules(scan)
    if 0 < scan.version < 4:
        notes.append(
            f"the scan is schema version {scan.version}: it stores no business "
            "rules or complexity; scan again with this lucille to show them"
        )
    _add_measures(graph["code"], complexity, scan.metrics)
    graph["architect"] = build_architect(graph, scan)
    graph["crud"] = build_crud(graph, scan)
    graph["lineage"] = build_lineage(graph, scan)
    return graph


_RUNTIME_PROGRAM_LANGS = frozenset({"COBOL", "PL/I", "assembler"})
_RUNTIME_FILE_KINDS = {"program": "program", "job": "job", "proc": "job"}


def _runtime_tier(executions: int, nonzero: list[int]) -> str:
    """Classify one execution count into ``hot`` / ``warm`` / ``cold`` / ``dead``."""
    if executions <= 0:
        return "dead"
    if executions < 10:
        return "cold"
    n = len(nonzero)
    if n < 5:
        if executions >= nonzero[-1] * 0.25:
            return "hot"
        if n >= 4 and executions <= nonzero[0]:
            return "cold"
        return "warm"
    hot_count = max(1, (n + 4) // 5)
    cold_count = max(1, (n + 2) // 4)
    if executions >= nonzero[n - hot_count]:
        return "hot"
    if executions <= nonzero[cold_count - 1]:
        return "cold"
    return "warm"


def _runtime_record_payload(row: dict[str, Any], tier: str) -> dict[str, Any]:
    executions = int(row.get("executions") or 0)
    avg_ms = row.get("avg_ms")
    cpu_ms = row.get("cpu_ms")
    period = row.get("period_days")
    raw_targets = row.get("dynamic_targets") or []
    return {
        "kind": str(row.get("kind") or "program").strip().lower(),
        "executions": executions,
        "avgMs": float(avg_ms) if avg_ms is not None else None,
        "cpuMs": float(cpu_ms) if cpu_ms is not None else None,
        "lastRun": str(row.get("last_run") or "") or None,
        "periodDays": int(period) if period is not None else None,
        "tier": tier,
        "dead": executions <= 0,
        "dynamicTargets": [str(t) for t in raw_targets if str(t).strip()],
        "source": str(row.get("source") or "") or None,
    }


def _index_runtime_rows(
    rows: list[dict[str, Any]],
) -> tuple[dict[tuple[str, str], dict[str, Any]], dict[str, dict[str, Any]]]:
    nonzero = sorted(e for e in (int(r.get("executions") or 0) for r in rows) if e > 0)
    by_key: dict[tuple[str, str], dict[str, Any]] = {}
    by_name: dict[str, dict[str, Any]] = {}
    for row in rows:
        name = str(row.get("name") or "").strip().upper()
        if not name:
            continue
        executions = int(row.get("executions") or 0)
        payload = _runtime_record_payload(row, _runtime_tier(executions, nonzero))
        kind = payload["kind"]
        by_key[(name, kind)] = payload
        existing = by_name.get(name)
        if existing is None or (
            existing["kind"] != "program"
            and (kind == "program" or executions > existing["executions"])
        ):
            by_name[name] = payload
    return by_key, by_name


def _file_runtime_candidates(entry: dict[str, Any]) -> list[str]:
    names: list[str] = []
    member = str(entry.get("name") or "").strip().upper()
    if member:
        names.append(member)
    stem = PurePosixPath(str(entry.get("p") or "")).stem.upper()
    if stem and stem not in names:
        names.append(stem)
    return names


def _match_file_runtime(
    entry: dict[str, Any],
    by_key: dict[tuple[str, str], dict[str, Any]],
    by_name: dict[str, dict[str, Any]],
) -> dict[str, Any] | None:
    expected = _RUNTIME_FILE_KINDS.get(str(entry.get("kind") or ""))
    candidates = _file_runtime_candidates(entry)
    if expected is not None:
        for cand in candidates:
            if (cand, expected) in by_key:
                return by_key[(cand, expected)]
    for cand in candidates:
        found = by_name.get(cand)
        if found is not None and (expected is None or found["kind"] == expected):
            return found
    return None


def _attach_file_runtime(
    graph: dict[str, Any],
    by_key: dict[tuple[str, str], dict[str, Any]],
    by_name: dict[str, dict[str, Any]],
    has_program_stats: bool,
    period_days: int | None,
) -> set[str]:
    dead_programs: set[str] = {
        name
        for (name, kind), val in by_key.items()
        if kind == "program" and val["dead"]
    }
    for entry in graph["files"]:
        matched = _match_file_runtime(entry, by_key, by_name)
        if matched is not None:
            entry["runtime"] = {k: v for k, v in matched.items() if k != "kind"}
        elif (
            has_program_stats
            and entry.get("kind") == "program"
            and entry.get("l") in _RUNTIME_PROGRAM_LANGS
        ):
            dead_rt: dict[str, Any] = {
                "executions": 0,
                "avgMs": None,
                "cpuMs": None,
                "lastRun": None,
                "periodDays": period_days,
                "tier": "dead",
                "dead": True,
                "dynamicTargets": [],
                "source": None,
            }
            entry["runtime"] = dead_rt
            candidates = _file_runtime_candidates(entry)
            if candidates:
                prog_name = candidates[0]
                dead_programs.add(prog_name)
                by_name.setdefault(prog_name, {"kind": "program", **dead_rt})
    return dead_programs


def _attach_runtime_stats(graph: dict[str, Any], scan: ScanData) -> None:
    """Attach ``graph["runtime"]`` and per-file ``runtime`` entries when
    ``scan.runtime_stats`` is non-empty; leave static graphs untouched when
    no runtime stats were imported."""
    if not scan.runtime_stats:
        return
    by_key, by_name = _index_runtime_rows(scan.runtime_stats)
    by_kind = dict(
        sorted(
            Counter(
                str(r.get("kind") or "program").strip().lower()
                for r in scan.runtime_stats
            ).items()
        )
    )
    periods = [
        int(r["period_days"])
        for r in scan.runtime_stats
        if r.get("period_days") is not None
    ]
    period_days = max(periods) if periods else None
    sources = sorted(
        {
            part.strip()
            for r in scan.runtime_stats
            for part in str(r.get("source") or "").split(",")
            if part.strip()
        }
    )
    dead_programs = _attach_file_runtime(
        graph, by_key, by_name, by_kind.get("program", 0) > 0, period_days
    )
    hot_programs = {
        name
        for (name, kind), val in by_key.items()
        if kind == "program" and val["tier"] == "hot"
    }
    graph["runtime"] = {
        "hasStats": True,
        "totalRecords": len(scan.runtime_stats),
        "totalExecutions": sum(
            int(r.get("executions") or 0) for r in scan.runtime_stats
        ),
        "deadProgramCount": len(dead_programs),
        "hotProgramCount": len(hot_programs),
        "periodDays": period_days,
        "sources": sources,
        "byKind": by_kind,
        "byName": by_name,
    }


def _add_measures(
    code: dict[str, dict[str, Any]],
    complexity: dict[str, Any],
    metrics: dict[str, dict[str, Any]],
) -> None:
    """Each program's ``complexity`` and stored ``metrics`` (risk, reach,
    dead code, tokens, tests), beside its code facts."""
    for path, found in complexity.items():
        code.setdefault(path, {})["complexity"] = found
    for path, measured in metrics.items():
        code.setdefault(path, {})["metrics"] = measured


def _add_bms_links(builder: _Builder, scan: ScanData, root: Path) -> None:
    """Link each program to the BMS screen map(s) it sends, so screens
    connect directly to their backing programs in Analyst and Developer views.
    The program uses the map (as the scan's ``sends_map`` row says), like a
    copybook it copies: an ``import`` from program to map, never a call
    from the map."""
    defined, sends = mapsets(scan, root)
    for prog_path, names in sends.items():
        for name in names:
            bms_path = defined.get(name)
            if bms_path and bms_path != prog_path:
                builder.links.add(
                    f"f:{prog_path}", f"f:{bms_path}", "import", name=name
                )


_IMS_FIELD_TYPE = {
    "C": "Character",
    "P": "Packed decimal",
    "X": "Hexadecimal",
    "F": "Fullword binary",
    "H": "Halfword binary",
    "Z": "Zoned decimal",
}
_SQL_LEN_RE = re.compile(r"\((\d+)(?:,\s*(\d+))?\)")


def _sql_byte_len(data_type: str) -> int:
    upper = data_type.upper()
    if "TIMESTAMP" in upper:
        return 26
    if "DATE" in upper:
        return 10
    if "TIME" in upper:
        return 8
    if "SMALLINT" in upper:
        return 2
    if "BIGINT" in upper:
        return 8
    if "INT" in upper:
        return 4
    m = _SQL_LEN_RE.search(upper)
    if m:
        n = int(m.group(1))
        return (n // 2) + 1 if "DEC" in upper or "NUM" in upper else max(1, n)
    return 8


def _read_def_text(root: Path | None, rel: str) -> str:
    from lucille.core.source_io import read_source

    if root is None:
        return ""
    path = root / rel
    if not path.is_file():
        return ""
    try:
        return read_source(path)
    except OSError:
        return ""


def _psb_views_by_seg(
    scan: ScanData, root: Path | None
) -> dict[str, list[dict[str, Any]]]:
    if root is None:
        return {}
    from lucille.defs import api as defs_api

    by_seg: dict[str, list[dict[str, Any]]] = defaultdict(list)
    for f in scan.files:
        if f.kind != "psb":
            continue
        text = _read_def_text(root, f.path)
        if not text:
            continue
        parsed = defs_api.parse_psb(text)
        for psb in parsed.psbs:
            psb_name = psb.name or f.name or Path(f.path).stem
            for pcb in psb.pcbs:
                for seg in pcb.sensitive_segments:
                    by_seg[seg.name.upper()].append(
                        {
                            "psb": psb_name,
                            "dbd": pcb.dbdname or "",
                            "procopt": seg.procopt or pcb.procopt or "",
                            "fields": [
                                {"n": sf.name, "start": sf.start or 0}
                                for sf in seg.fields
                            ],
                        }
                    )
    return by_seg


def _dbd_schemas(
    text: str, rel: str, psb_views: dict[str, list[dict[str, Any]]]
) -> dict[str, dict[str, Any]]:
    if not text:
        return {}
    from lucille.defs import api as defs_api

    parsed = defs_api.parse_dbd(text)
    out: dict[str, dict[str, Any]] = {}
    for db in parsed.databases:
        for seg in db.segments:
            fields = [
                {
                    "off": max(0, (fld.start or 1) - 1),
                    "len": fld.bytes or 0,
                    "n": fld.name,
                    "type": _IMS_FIELD_TYPE.get(
                        (fld.type or "C").upper(), fld.type or "C"
                    ),
                    "key": bool(fld.sequence),
                    "unique": bool(fld.unique),
                }
                for fld in seg.fields
            ]
            out[seg.name.upper()] = {
                "kind": "ims",
                "source": rel,
                "database": db.name,
                "parent": seg.parent or "",
                "bytes": seg.bytes or 0,
                "fields": fields,
                "psbs": psb_views.get(seg.name.upper(), []),
                "text": text[:6000],
            }
    return out


def _ddl_schemas(text: str, rel: str) -> dict[str, dict[str, Any]]:
    if not text:
        return {}
    from lucille.defs import api as defs_api

    parsed = defs_api.parse_ddl(text)
    out: dict[str, dict[str, Any]] = {}
    for tbl in parsed.tables:
        pk_set = {k.upper() for k in tbl.primary_key}
        cols = [
            {
                "pos": col.position,
                "n": col.name,
                "type": col.data_type,
                "nullable": col.nullable,
                "pk": col.name.upper() in pk_set,
                "len": _sql_byte_len(col.data_type),
            }
            for col in tbl.columns
        ]
        out[tbl.name.upper()] = {
            "kind": "db2",
            "source": rel,
            "pk": list(tbl.primary_key),
            "columns": cols,
            "text": text[:6000],
        }
    return out


def _devres(scan: ScanData, root: Path | None = None) -> list[dict[str, Any]]:
    """The IMS segments and DB2 tables the definition members declare, with
    their DBD/PSB or DDL field layouts for the database drill-downs."""
    out: list[dict[str, Any]] = []
    seen: set[tuple[str, str]] = set()
    psb_views = _psb_views_by_seg(scan, root)
    for f in scan.files:
        if f.kind == "dbd":
            schemas = _dbd_schemas(_read_def_text(root, f.path), f.path, psb_views)
            for name in f.defines.get("ims_segment", []):
                if ("ims", name) in seen:
                    continue
                seen.add(("ims", name))
                db = f.name or Path(f.path).stem
                entry: dict[str, Any] = {
                    "kind": "ims_segment",
                    "parent": "ims_databases",
                    "name": name,
                    "summary": f"IMS segment of database {db} ({f.path}).",
                    "file": f.path,
                }
                if name.upper() in schemas:
                    entry["schema"] = schemas[name.upper()]
                out.append(entry)
        elif f.kind == "ddl":
            schemas = _ddl_schemas(_read_def_text(root, f.path), f.path)
            for name in f.defines.get("table", []):
                if ("db2", name) in seen or name.upper().startswith("SYSIBM."):
                    continue
                seen.add(("db2", name))
                entry = {
                    "kind": "db2_table",
                    "parent": "db2_databases",
                    "name": name,
                    "summary": f"DB2 table defined in {f.path}.",
                    "file": f.path,
                }
                if name.upper() in schemas:
                    entry["schema"] = schemas[name.upper()]
                out.append(entry)
    return out


def _areas(scan: ScanData, root: Path, builder: _Builder, words: _Words) -> list[Area]:
    """The business areas of the online programs, plus batch jobs and
    non-screen programs grouped by execution, purpose, or shared data."""
    defined, sends = mapsets(scan, root)
    senders = {
        p: [defined[m] for m in names if m in defined] for p, names in sends.items()
    }
    programs = {f.path for f in scan.files if f.kind == "program"}
    calls: dict[str, set[str]] = defaultdict(set)
    exec_links: dict[str, set[str]] = defaultdict(set)
    exec_programs: set[str] = set()
    data_links: dict[str, set[str]] = defaultdict(set)
    for row in builder.links.as_json():
        a, b = row["a"], row["b"]
        if a.startswith("f:") and b.startswith("f:"):
            fa, fb = a[2:], b[2:]
            if fa != fb:
                if row["k"] == "call" and fa in programs and fb in programs:
                    calls[fa].add(fb)
                if row["k"] == "call" and fb in programs:
                    exec_programs.add(fa)
                if row["k"] in ("call", "import"):
                    exec_links[fa].add(fb)
                    exec_links[fb].add(fa)
        elif a.startswith("f:") and b.startswith("n:ext.") and row["k"] == "data":
            data_links[a[2:]].add(b)
    areas = business_areas(senders, calls, words.titles, words.purposes)
    candidates = sorted(
        f.path
        for f in scan.files
        if f.kind == "program"
        or (f.kind in ("job", "proc") and f.path in exec_programs)
    )
    return extend_areas_with_batch(
        areas, candidates, exec_links, words.purposes, data_links
    )


def _files(
    builder: _Builder,
    owner: dict[str, str],
    loc: dict[str, int],
    lang: dict[str, str],
    words: _Words,
) -> list[dict[str, Any]]:
    out_kinds: dict[str, Counter[str]] = defaultdict(Counter)
    for row in builder.links.as_json():
        if row["a"].startswith("f:"):
            out_kinds[row["a"][2:]][row["k"]] += row["w"]
    by_source: dict[int, list[ScanLink]] = defaultdict(list)
    for link in builder.scan.links:
        by_source[link.source_id].append(link)
    out = []
    for f in builder.scan.files:
        entry: dict[str, Any] = {
            "p": f.path,
            "n": owner[f.path],
            "r": ".",
            "l": lang[f.path],
            # The scan's kind (program, copybook, job, ...): the mock panel
            # shows on a COBOL "program" only.
            "kind": f.kind,
            "loc": loc[f.path],
            "name": _member_name(f),
            "d": _describe(f, out_kinds[f.path], words),
            "auto": not words.about(f.path),
        }
        if owner[f.path].startswith("area."):
            entry["tn"] = part_of(f)
        symbols = _symbols(f, by_source[f.id])
        if symbols:
            entry["s"] = symbols
        out.append(entry)
    return out


#: Data cards a flow's board adds beside its steps, at most.
MAX_FLOW_DATA = 10


def _add_flow_data(graph: dict[str, Any]) -> None:
    """Each flow's ``data``: the datasets, tables and IMS databases its
    steps read or change, so its board shows them as cards beside the
    programs (those changed first)."""
    stores = {n["id"] for n in graph["nodes"] if n.get("parent", "") and _is_store(n)}
    uses: dict[str, list[tuple[int, str]]] = defaultdict(list)
    for row in graph["links"]:
        if row["k"] == "data" and row["b"][2:] in stores and row["a"].startswith("f:"):
            uses[row["a"]].append((row["w"], row["b"]))
    for flow in graph["flows"] + graph.get("more_flows", []):
        found: dict[str, int] = {}
        for step in flow["steps"]:
            for weight, ref in uses.get(step["ref"], []):
                found[ref] = found.get(ref, 0) + weight
        ranked = sorted(found, key=lambda r: (-found[r], r))[:MAX_FLOW_DATA]
        if ranked:
            flow["data"] = ranked


def _is_store(node: dict[str, Any]) -> bool:
    return (
        node["kind"] == "external"
        and ".g." not in node["id"]
        and any(node["id"].startswith(p + ".") for p in _STORE_PARTS)
    )


def _member_name(file: ScanFile) -> str:
    """A job by its JCL member (what schedulers and people call it; many
    members share a JOB card name), anything else by its scan name."""
    if file.kind == "job":
        return PurePosixPath(file.path).stem.upper()
    return file.name


#: Journeys the tour plays, at most.
TOUR_JOURNEYS = 3


def _tour(graph: dict[str, Any]) -> list[dict[str, str]]:
    """The Start here tour: what the application does, its business areas,
    three journeys through its screens and its batch work, each played
    with Play it."""
    project = graph["project"]
    steps = [
        {
            "ref": "root",
            "kicker": "What the app does",
            "title": project["name"],
            "note": project["summary"],
        }
    ]
    files = {f["p"]: f for f in graph["files"]}
    for flow in [f for f in graph["flows"] if f["id"].startswith("online.")][
        :TOUR_JOURNEYS
    ]:
        target = re.sub(r"-\d+$", "", flow["id"].removeprefix("online."))
        last = next(  # the screen the journey is to, else where it starts
            (
                s["ref"]
                for s in flow["steps"]
                if PurePosixPath(s["ref"]).stem.upper() == target
            ),
            flow["steps"][0]["ref"] if flow["steps"] else "root",
        )
        steps.append(
            {
                "ref": last,
                "kicker": "A journey people make",
                "title": flow["title"].removeprefix("Online: "),
                "note": flow.get("description", ""),
                "flow": flow["id"],
            }
        )
    batch = next(
        (
            f
            for prefix in ("sched.", "chain.", "job.")
            for f in graph["flows"]
            if f["id"].startswith(prefix)
        ),
        None,
    )
    if batch is not None:
        first = batch["steps"][0]["ref"] if batch["steps"] else "root"
        steps.append(
            {
                "ref": first if first[2:] in files or first == "root" else "root",
                "kicker": "The batch work",
                "title": batch["title"],
                "note": batch.get("description", ""),
                "flow": batch["id"],
            }
        )
    if len(steps) < 2:  # nothing to play: the parts, as before
        steps += [
            {"ref": f"n:{n['id']}", "title": n["label"], "note": n["summary"]}
            for n in graph["nodes"]
            if n["parent"] is None and n["summary"]
        ][:7]
    return steps


def _meta(scan: ScanData, root: Path, files: int, loc: int) -> dict[str, Any]:
    name = Path(scan.repo_root).name or "repository"
    now = datetime.now(UTC).strftime("%Y-%m-%dT%H:%M:%SZ")
    return {
        "generatedAt": now,
        # A read-only map: no Ask bar, Fix prompts or Export (they need
        # floorplan's Node server, which lucille does not ship yet).
        "exported": {"at": now},
        "scanAt": scan.scanned_at,
        "rootName": name,
        "root": str(root.resolve()),
        "audience": "developers",
        "agent": "none",
        "generator": f"lucille {__version__}",
        "repos": [{"path": ".", "name": name}],
        "counts": {"files": files, "loc": loc, "unassigned": 0},
    }
