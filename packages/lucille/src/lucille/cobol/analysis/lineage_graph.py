"""Field lineage across programs (layer 2): join per-program flow reports
through datasets, CALLs and DB2 tables, and answer "what does this field
feed" / "where does this field's value come from".

Input is one ``FieldFlowReport`` per program (``field_lineage.py``), as an
object or as its ``to_dict()`` form -- the form the LegacyLens backend
stores -- plus, for files, which dataset each program's DD names are bound
to. Bindings come from whatever parsed the JCL (lu jcl, or the
backend's ``COBOL_DATASET_READS/WRITES`` rows); this module has no JCL
reader of its own and depends on none.

Joins:

- **datasets**: a writer's output-port field and a reader's input-port field
  on the same dataset meet on overlapping byte ranges (``exact`` when the
  ranges coincide, ``overlap`` otherwise). GDG relative references
  (``(0)``, ``(+1)``) and absolute generations (``.G0001V00``) normalise to
  the base name; ``&&`` temporaries only join within their own job.
  ``Passthrough``s describe utility steps (IEBGENER, IDCAMS REPRO, DFSORT
  without reformatting) that carry bytes from one dataset to another.
- **CALL**: argument *n* of a caller meets parameter *n* of the callee's
  ``PROCEDURE DIVISION USING``, on byte ranges within the argument. A
  callee with no report (not in the scan, or not COBOL) is *opaque*: every
  value passed to it is assumed to reach every value it hands back, marked
  ``confidence="opaque"``.
- **DB2**: a program writing ``TABLE.COLUMN`` meets every program reading it.

Example:
    ```python
    graph = LineageGraph(reports, bindings=[DatasetBinding("FEECALC", "TRANIN",
                                                           "BANK.PROD.TRAN.DAILY")])
    result = graph.impact("HV-TRAN-AMOUNT", program="CHKCLR")
    for hit in result.hits:
        print(hit.program, hit.field, [h.label for h in hit.path])
    ```
"""

from __future__ import annotations

import re
from collections import deque
from collections.abc import Sequence
from dataclasses import dataclass, field
from typing import Any

from ._names import split_qualified_name
from .caveats import caveats_text
from .field_lineage import (
    ITEM,
    PORT_CALL,
    PORT_FILE,
    PORT_LINKAGE,
    PORT_SQL,
    VALUE_CHANGING_KINDS,
    FieldFlowReport,
    normalize_ddname,
    overlay_class,
    window_from_dict,
)

#: System interfaces a CALL reaches that are neither a business program
#: nor a value transformer: MQ, IMS DL/I, LE callable services, DB2 attach.
#: Values sent to them leave (a queue, a database segment); values they hand
#: back come from outside. Never treated as an opaque pass-through.
_MQI_CALLS = (
    "MQBACK|MQBEGIN|MQBUFMH|MQCB|MQCLOSE|MQCMIT|MQCONN|MQCONNX|MQCRTMH|MQCTL"
    "|MQDISC|MQDLTMH|MQDLTMP|MQGET|MQINQ|MQINQMP|MQMHBUF|MQOPEN|MQPUT|MQPUT1"
    "|MQSET|MQSETMP|MQSTAT|MQSUB|MQSUBRQ"
)
_INTERFACE_RE = re.compile(
    rf"^({_MQI_CALLS}|CBLTDLI|AIBTDLI|CEETDLI|AERTDLI|ASMTDLI|PLITDLI|CTDLI"
    r"|CEE[A-Z0-9]+|DSNTIAR|DSNTIAC|DSNALI|DSNHLI|DSNRLI|ILBO[A-Z0-9]*|IGZ[A-Z0-9]*)$"
)
#: ``DD DUMMY`` / ``DSN=NULLFILE``: nothing is read or kept, so nothing joins.
_NULL_DATASETS = frozenset({"NULLFILE", "DUMMY"})
_DUP_SUFFIX_RE = re.compile(r"#\d+$")

_GDG_RELATIVE_RE = re.compile(r"\(\s*[+-]?\d+\s*\)$")
_GDG_ABSOLUTE_RE = re.compile(r"\.G\d{4}V\d{2}$")

# Node keys. Program-scoped: ("P", program, kind, name, offset, length), and
# ("O", program, callee): the hub of one program's CALLs to an opaque callee
# (every argument sent -> hub -> every argument handed back; a hub instead of
# an edge per sent/back pair keeps that join linear, not quadratic).
# Shared: ("D", dataset, offset, length) and ("T", "TABLE.COLUMN").
NodeKey = tuple[Any, ...]


def _node_program(node: NodeKey) -> str | None:
    """The program a node belongs to (a port, an item or an opaque-call hub)."""
    return node[1] if node[0] in ("P", "O") else None


#: (node, overlay class of the edge it arrived over: see ``overlay_class``).
_State = tuple[NodeKey, int]

#: The caveat a second report for one PROGRAM-ID raises, naming the program.
_DUPLICATE_PROGRAM = re.compile(r"PROGRAM-ID (\S+) appears in more than one report")


def normalize_dataset(name: str, job: str | None = None) -> str:
    """The identity a dataset name joins on."""
    text = name.strip().strip("'\"").upper()
    text = _GDG_RELATIVE_RE.sub("", text)
    text = _GDG_ABSOLUTE_RE.sub("", text)
    if text.startswith("&&") or text.startswith("&") and not text.startswith("&&"):
        return f"{(job or '?').upper()}/{text}"
    return text


@dataclass(frozen=True)
class DatasetBinding:
    """One program's DD name bound to a dataset by a job step."""

    program: str
    ddname: str
    dataset: str
    job: str | None = None
    step: str | None = None

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> DatasetBinding:
        return cls(
            program=str(data["program"]),
            ddname=str(data["ddname"]),
            dataset=str(data["dataset"]),
            job=data.get("job"),
            step=data.get("step"),
        )


@dataclass(frozen=True)
class Passthrough:
    """A utility step that copies records from one dataset to another.

    ``kind="copy"`` keeps every byte where it was (IEBGENER, IDCAMS REPRO,
    a DFSORT that only sorts or filters). ``aggregate_ranges`` are the
    0-based ``(offset, length)`` ranges a DFSORT ``SUM FIELDS`` rewrites in
    place; bytes there arrive with ``kind="aggregate"``. ``kind="reformat"``
    (INREC/OUTREC/BUILD) moves bytes in ways this module does not
    interpret: the flow stops there, with a caveat.
    """

    input: str
    output: str
    kind: str = "copy"
    aggregate_ranges: tuple[tuple[int, int], ...] = ()
    job: str | None = None
    step: str | None = None
    program: str | None = None

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> Passthrough:
        return cls(
            input=str(data["input"]),
            output=str(data["output"]),
            kind=str(data.get("kind") or "copy"),
            aggregate_ranges=tuple(
                (int(r[0]), int(r[1])) for r in data.get("aggregate_ranges") or []
            ),
            job=data.get("job"),
            step=data.get("step"),
            program=data.get("program"),
        )


@dataclass(frozen=True)
class _EdgeInfo:
    kind: str
    line: int = 0
    statement: str = ""
    confidence: str = "exact"
    cross: bool = False
    guarded: bool = False
    #: The file ``line`` is in, when the report was stamped with a source
    #: map (``apply_source_map``): a copybook's line and the program's own
    #: line of the same number are told apart by it (#489).
    origin_file: str | None = None
    #: The paragraph of the statement and its line in the parsed text, which
    #: order two edges of one program (see ``LineageGraph._overwritten``).
    paragraph: str | None = None
    seq_line: int = 0
    #: The reference modifiers on the edge's source and target operands
    #: (``LineageEdge.source_window`` / ``target_window``).
    source_window: tuple[int | None, int | None] | None = None
    target_window: tuple[int | None, int | None] | None = None


@dataclass(frozen=True)
class Overwrite:
    """A statement on an impact path's way that replaces the value the path
    carries before the path reads it again: the path is one the value may
    not take."""

    program: str
    field: str
    line: int
    statement: str
    origin_file: str | None = None

    def to_dict(self) -> dict[str, Any]:
        return {
            "program": self.program,
            "field": self.field,
            "line": self.line,
            "statement": self.statement,
        }


@dataclass(frozen=True)
class Hop:
    """One step of an impact path."""

    program: str | None
    node: str
    kind: str
    line: int
    statement: str
    confidence: str
    #: The file ``line`` is in, when known (see ``_EdgeInfo.origin_file``).
    #: Not part of ``to_dict()``: the CLI JSON shape is unchanged.
    origin_file: str | None = None
    #: The reference modifiers on the edge into this hop, as on
    #: ``_EdgeInfo``; not part of ``to_dict()`` either.
    source_window: tuple[int | None, int | None] | None = None
    target_window: tuple[int | None, int | None] | None = None

    @property
    def label(self) -> str:
        return f"{self.program}:{self.node}" if self.program else self.node

    def to_dict(self) -> dict[str, Any]:
        return {
            "program": self.program,
            "node": self.node,
            "kind": self.kind,
            "line": self.line,
            "statement": self.statement,
            "confidence": self.confidence,
        }


@dataclass(frozen=True)
class ImpactHit:
    """A field (or table column, or dataset range) the start field reaches."""

    program: str | None
    field: str
    node_kind: str
    path: tuple[Hop, ...]
    #: Statements that overwrite, unconditionally and in the same paragraph,
    #: a field between the path writing it and reading it again.
    overwritten: tuple[Overwrite, ...] = ()

    @property
    def derived(self) -> bool:
        return any(hop.kind in VALUE_CHANGING_KINDS for hop in self.path)

    @property
    def confidence(self) -> str:
        order = ["exact", "overlap", "candidate", "opaque"]
        worst = 0
        for hop in self.path:
            if hop.confidence in order:
                worst = max(worst, order.index(hop.confidence))
        return order[worst]

    def to_dict(self) -> dict[str, Any]:
        return {
            "program": self.program,
            "field": self.field,
            "node_kind": self.node_kind,
            "derived": self.derived,
            "confidence": self.confidence,
            "path": [hop.to_dict() for hop in self.path],
            **(
                {"overwritten": [o.to_dict() for o in self.overwritten]}
                if self.overwritten
                else {}
            ),
        }


@dataclass
class ImpactResult:
    start: list[str]
    direction: str
    depth: int | None
    hits: list[ImpactHit] = field(default_factory=list)
    caveats: list[str] = field(default_factory=list)
    #: False when nothing in any report matched the start.
    start_found: bool = True
    #: Facts about the answer that are not gaps in it (a declared field
    #: with no value flow at all).
    notes: list[str] = field(default_factory=list)
    #: The caveats (also in ``caveats``) saying the start named several
    #: fields of one program, for a caller that reports ambiguity apart.
    ambiguous: list[str] = field(default_factory=list)

    @property
    def programs(self) -> list[str]:
        return sorted({h.program for h in self.hits if h.program})

    @property
    def tables(self) -> list[str]:
        return sorted({h.field for h in self.hits if h.node_kind == "table"})

    @property
    def datasets(self) -> list[str]:
        return sorted(
            {h.field.split("@")[0] for h in self.hits if h.node_kind == "dataset"}
        )

    def to_dict(self) -> dict[str, Any]:
        return {
            "start": self.start,
            "direction": self.direction,
            "depth": self.depth,
            "programs": self.programs,
            "tables": self.tables,
            "datasets": self.datasets,
            "hits": [h.to_dict() for h in self.hits],
            "caveats": list(self.caveats),
            "start_found": self.start_found,
            "notes": list(self.notes),
        }

    def _format_hit_line(self, hit: ImpactHit) -> str:
        last = hit.path[-1] if hit.path else None
        where = f" line {last.line}" if last and last.line else ""
        tags = [last.kind] if last else []
        if hit.derived:
            tags.append("derived")
        if hit.confidence != "exact":
            tags.append(hit.confidence)
        # Read from the hit back toward the start: "<-" (fed by)
        # going forward, "->" (feeds) going backward.
        # An in-place change (#748) repeats its item's node: shown
        # once, with the statement that changed it.
        steps: list[str] = []
        previous: Hop | None = None
        for h in hit.path[:-1]:
            if h.kind in ("redefines", "occurrence"):
                continue
            if previous is not None and h.label == previous.label:
                steps[-1] = f"{h.label} ({h.statement or h.kind} line {h.line})"
            else:
                steps.append(h.label)
            previous = h
        via = (" <- " if self.direction == "forward" else " -> ").join(reversed(steps))
        label = f"port {hit.field}" if hit.node_kind == "port" else hit.field
        return f"  {label}{where}  [{', '.join(tags)}]" + (
            f"\n      via {via}" if via else ""
        )

    def to_text(self) -> str:
        arrow = "feeds" if self.direction == "forward" else "is fed by"
        head = ", ".join(self.start) or "<nothing>"
        lines = [f"{head} {arrow}:", ""]
        if self.tables:
            lines.append("Tables: " + ", ".join(self.tables))
        if self.datasets:
            lines.append("Datasets: " + ", ".join(self.datasets))
        lines.append(f"Programs ({len(self.programs)}): " + ", ".join(self.programs))
        by_program: dict[str, list[ImpactHit]] = {}
        for hit in self.hits:
            # Ports too (console, an unbound DD, a CALL, a LINKAGE
            # parameter): that is where the trail leaves the program, and
            # the JSON lists them (#528).
            if hit.node_kind in ("item", "port") and hit.program:
                by_program.setdefault(hit.program, []).append(hit)
        for program in sorted(by_program):
            lines.append("")
            lines.append(program)
            for hit in by_program[program]:
                lines.append(self._format_hit_line(hit))
        if self.notes:
            lines.append("")
            lines.append("Notes:")
            lines += [f"  - {n}" for n in self.notes]
        lines.extend(caveats_text(self.caveats))
        return "\n".join(lines) + "\n"


@dataclass(frozen=True)
class KeyRelationship:
    """Values of ``source`` are used to look up records/rows by ``key``:
    a candidate key relationship between two datasets or tables."""

    source: str
    key: str
    program: str
    item: str
    line: int
    statement: str

    def to_dict(self) -> dict[str, Any]:
        return {
            "source": self.source,
            "key": self.key,
            "program": self.program,
            "item": self.item,
            "line": self.line,
            "statement": self.statement,
        }


def _opaque_caveat(callees: list[str]) -> str:
    return (
        "not in the scan (or not COBOL), so assumed to pass every input "
        "argument through to every output argument: " + ", ".join(sorted(callees))
    )


def _overlaps(
    a: tuple[int | None, int | None], b: tuple[int | None, int | None]
) -> bool:
    (ao, al), (bo, bl) = a, b
    if ao is None or bo is None or al is None or bl is None:
        return True
    return ao < bo + bl and bo < ao + al


def add_written_names(
    report: dict[str, Any] | None, replaced: dict[str, list[str]] | None
) -> None:
    """Give a lineage report ``written_names``: each name a ``COPY ...
    REPLACING`` changed, as the copybook spells it, mapped to the names of
    the report's items it became (``:P:-AMT`` -> ``["CURR-AMT"]``), so a
    field can be asked for by the name the copybook declares. *replaced*
    is ``ParseResult.expansion_replaced_names``."""
    if not report or not replaced:
        return
    declared = {
        str(item.get("name") or "").upper() for item in report.get("items") or []
    }
    written = {
        word: hits
        for word, words in replaced.items()
        if (hits := [w for w in words if w in declared])
    }
    if written:
        report["written_names"] = written


class LineageGraph:
    """The cross-program field-flow graph built from per-program reports."""

    def __init__(
        self,
        reports: Sequence[FieldFlowReport | dict[str, Any]],
        bindings: Sequence[DatasetBinding | dict[str, Any]] = (),
        passthroughs: Sequence[Passthrough | dict[str, Any]] = (),
        join_edges: Sequence[dict[str, Any]] | None = None,
        join_caveats: Sequence[str] | None = None,
        unjoined: Sequence[str] | None = None,
    ) -> None:
        """``join_edges`` (the output of :meth:`join_edges` on an earlier
        graph over the same reports) replaces the joins: the backend computes
        them once, at upload, and builds the graph from its stored rows
        afterwards without the JCL. ``bindings`` / ``passthroughs`` are then
        ignored.

        ``join_caveats`` and ``unjoined`` restore what the joins said besides
        their edges (a reformatting utility step, an opaque callee, a DD no
        JCL binds): the ``"caveats"`` and ``"unjoined"`` of
        :meth:`join_state`. Without them a graph rebuilt from stored edges
        only re-derives the opaque-callee caveat and has no ``unjoined``.
        When ``join_edges`` is None, ``unjoined`` is ignored and
        ``join_caveats`` are added to the joins' own caveats: what the
        binding source could not read (``lineage_jcl.bindings_from_jobs``'s
        ``caveats``).
        """
        self.reports: dict[str, dict[str, Any]] = {}
        duplicates: list[str] = []
        for report in reports:
            data = report.to_dict() if isinstance(report, FieldFlowReport) else report
            program = str(data.get("program_id") or "").upper()
            if program in self.reports:
                if program not in duplicates:
                    duplicates.append(program)
                continue
            self.reports[program] = data
        self.bindings = [
            b if isinstance(b, DatasetBinding) else DatasetBinding.from_dict(b)
            for b in bindings
        ]
        self.passthroughs = [
            p if isinstance(p, Passthrough) else Passthrough.from_dict(p)
            for p in passthroughs
        ]
        self.caveats: list[str] = [
            f"PROGRAM-ID {program} appears in more than one report; only the "
            "first is in the graph"
            for program in duplicates
        ]
        self.unjoined: list[str] = []
        self.opaque_callees: list[str] = []
        #: The caveats the joins themselves raised (what :meth:`join_state`
        #: exports), apart from the reports' own.
        self._join_caveats: list[str] = []
        self._out: dict[NodeKey, list[tuple[NodeKey, _EdgeInfo]]] = {}
        self._in: dict[NodeKey, list[tuple[NodeKey, _EdgeInfo]]] = {}
        self._joins: list[tuple[NodeKey, NodeKey, _EdgeInfo]] = []
        #: field -> (paragraph, parsed line, statement, line on disk, file)
        #: of each statement replacing all of its value (the reports'
        #: ``overwrites``).
        self._overwrites: dict[
            NodeKey, list[tuple[str, int, str, int, str | None]]
        ] = {}
        #: Item -> the statements that change it in place (a report's
        #: ``in_place``, #748): a path through one carries a computed value.
        self._in_place: dict[NodeKey, list[_EdgeInfo]] = {}
        self._recording = False
        self._build(join_edges, join_caveats, unjoined)

    # -- building ----------------------------------------------------------

    def _add(self, src: NodeKey, dst: NodeKey, info: _EdgeInfo) -> None:
        if src == dst:
            return
        if self._recording:
            self._joins.append((src, dst, info))
        self._out.setdefault(src, []).append((dst, info))
        self._in.setdefault(dst, []).append((src, info))

    @staticmethod
    def _pnode(program: str, node: dict[str, Any]) -> NodeKey:
        return (
            "P",
            program,
            node["kind"],
            node["name"],
            node.get("offset"),
            node.get("length"),
        )

    def _join_caveat(self, text: str) -> None:
        self._join_caveats.append(text)
        self.caveats.append(text)

    def _ingest_program(
        self,
        program: str,
        data: dict[str, Any],
        written: dict[str, set[NodeKey]],
        read: dict[str, set[NodeKey]],
    ) -> None:
        for edge in data.get("edges") or []:
            src = self._pnode(program, edge["source"])
            dst = self._pnode(program, edge["target"])
            self._add(
                src,
                dst,
                _EdgeInfo(
                    kind=edge.get("kind") or "",
                    line=int(
                        (edge.get("origin") or {}).get("line") or edge.get("line") or 0
                    ),
                    statement=edge.get("statement") or "",
                    confidence="exact" if edge.get("exact", True) else "overlap",
                    guarded=bool(edge.get("guarded")),
                    origin_file=(edge.get("origin") or {}).get("file"),
                    paragraph=edge.get("paragraph"),
                    seq_line=int(edge.get("line") or 0),
                    source_window=window_from_dict(edge.get("source_window")),
                    target_window=window_from_dict(edge.get("target_window")),
                ),
            )
            if src[2] != ITEM:
                read.setdefault(program, set()).add(src)
            if dst[2] != ITEM:
                written.setdefault(program, set()).add(dst)
        for edge in data.get("overwrites") or []:
            origin = edge.get("origin") or {}
            self._overwrites.setdefault(
                self._pnode(program, edge["target"]), []
            ).append(
                (
                    edge.get("paragraph") or "",
                    int(edge.get("line") or 0),
                    edge.get("statement") or "",
                    int(origin.get("line") or edge.get("line") or 0),
                    origin.get("file"),
                )
            )
        for edge in data.get("in_place") or []:
            self._in_place.setdefault(self._pnode(program, edge["source"]), []).append(
                _EdgeInfo(
                    kind=edge.get("kind") or "",
                    line=int(
                        (edge.get("origin") or {}).get("line") or edge.get("line") or 0
                    ),
                    statement=edge.get("statement") or "",
                    guarded=bool(edge.get("guarded")),
                    origin_file=(edge.get("origin") or {}).get("file"),
                )
            )

    def _load_stored_joins(
        self,
        join_edges: Sequence[dict[str, Any]],
        join_caveats: Sequence[str] | None,
        unjoined: Sequence[str] | None,
    ) -> None:
        # Recorded again, so the rebuilt graph exports the same state.
        self._recording = True
        for edge in join_edges:
            self._load_join_edge(edge)
        self._recording = False
        if join_caveats is not None:
            for caveat in join_caveats:
                self._join_caveat(str(caveat))
        elif self.opaque_callees:
            self._join_caveat(_opaque_caveat(self.opaque_callees))
        self.unjoined = [str(u) for u in unjoined or []]

    def _collect_report_caveats(self) -> None:
        for caveat_source in self.reports.values():
            for caveat in caveat_source.get("caveats") or []:
                text = f"{caveat_source.get('program_id')}: {caveat}"
                if text not in self.caveats:
                    self.caveats.append(text)

    def _build(
        self,
        join_edges: Sequence[dict[str, Any]] | None,
        join_caveats: Sequence[str] | None = None,
        unjoined: Sequence[str] | None = None,
    ) -> None:
        # Ports by role: written (an intra edge ends there: the value leaves
        # the program) and read (an intra edge starts there).
        written: dict[str, set[NodeKey]] = {}
        read: dict[str, set[NodeKey]] = {}
        for program, data in self.reports.items():
            self._ingest_program(program, data, written, read)
        # Sorted, so the joins add edges (and so report paths) in the same
        # order on every run: a set of tuples of str iterates in hash order.
        written_ports = {p: sorted(v, key=repr) for p, v in written.items()}
        read_ports = {p: sorted(v, key=repr) for p, v in read.items()}
        if join_edges is None:
            self._recording = True
            self._join_files(written_ports, read_ports)
            self._join_sql(written_ports, read_ports)
            self._join_calls(written_ports, read_ports)
            self._recording = False
            # What the binding source could not read (a JCL step left out,
            # from ``lineage_jcl.bindings_from_jobs(jobs, caveats)``).
            for caveat in join_caveats or []:
                if str(caveat) not in self._join_caveats:
                    self._join_caveat(str(caveat))
        else:
            self._load_stored_joins(join_edges, join_caveats, unjoined)
        self._collect_report_caveats()

    def join_edges(self) -> list[dict[str, Any]]:
        """The edges the joins added (dataset, utility, CALL, table and
        opaque pass-through), JSON-shaped, in a stable order: what a caller
        stores to rebuild this graph later with ``LineageGraph(reports,
        join_edges=...)``. Node keys are lists: ``["P", program, kind, name,
        offset, length]``, ``["O", program, callee]`` (an opaque callee's
        hub), ``["D", dataset, offset, length]`` or ``["T",
        "TABLE.COLUMN"]``."""
        return [
            {
                "source": list(src),
                "target": list(dst),
                "kind": info.kind,
                "line": info.line,
                "statement": info.statement,
                "confidence": info.confidence,
                "cross": info.cross,
            }
            for src, dst, info in self._joins
        ]

    @property
    def join_caveats(self) -> list[str]:
        """The caveats the joins raised (JCL bindings, utility steps): about
        jobs, steps and datasets, not about one program's own flows."""
        return list(self._join_caveats)

    def join_state(self) -> dict[str, Any]:
        """Everything the joins produced, JSON-shaped: ``{"edges":
        join_edges(), "caveats": [...], "unjoined": [...]}``. Rebuild with
        ``LineageGraph(reports, join_edges=state["edges"],
        join_caveats=state["caveats"], unjoined=state["unjoined"])`` for a
        graph whose ``to_dict()`` and impact caveats match this one."""
        return {
            "edges": self.join_edges(),
            "caveats": list(self._join_caveats),
            "unjoined": list(self.unjoined),
        }

    def _load_join_edge(self, edge: dict[str, Any]) -> None:
        info = _EdgeInfo(
            kind=str(edge.get("kind") or ""),
            line=int(edge.get("line") or 0),
            statement=str(edge.get("statement") or ""),
            confidence=str(edge.get("confidence") or "exact"),
            cross=bool(edge.get("cross")),
        )
        self._add(tuple(edge["source"]), tuple(edge["target"]), info)
        if info.kind == "opaque-call":
            callee = info.statement.removeprefix("CALL ")
            if callee and callee not in self.opaque_callees:
                self.opaque_callees.append(callee)

    def _datasets_for(self, program: str, ddname: str) -> list[DatasetBinding]:
        dd = normalize_ddname(ddname)
        return [
            b
            for b in self.bindings
            if b.program.upper() == program and normalize_ddname(b.ddname) == dd
        ]

    def _bind_file_port(
        self,
        program: str,
        role: str,
        node: NodeKey,
        ranges: dict[str, set[tuple[int | None, int | None]]],
        readers: dict[str, list[NodeKey]],
        unbound: set[str],
    ) -> None:
        bindings = [
            b
            for b in self._datasets_for(program, node[3])
            if normalize_dataset(b.dataset) not in _NULL_DATASETS
        ]
        if not bindings:
            unbound.add(f"{program}: DD {node[3]}")
            return
        for binding in bindings:
            dsn = normalize_dataset(binding.dataset, binding.job)
            span = (node[4], node[5])
            if role == "out":
                ranges.setdefault(dsn, set()).add(span)
                self._add(
                    node,
                    ("D", dsn, *span),
                    _EdgeInfo("dataset", statement=f"DD {node[3]}", cross=True),
                )
            else:
                readers.setdefault(dsn, []).append(node)

    def _collect_file_ports(
        self, written: dict[str, list[NodeKey]], read: dict[str, list[NodeKey]]
    ) -> tuple[
        dict[str, set[tuple[int | None, int | None]]],
        dict[str, list[NodeKey]],
        set[str],
    ]:
        ranges: dict[str, set[tuple[int | None, int | None]]] = {}
        readers: dict[str, list[NodeKey]] = {}
        unbound: set[str] = set()
        for program in self.reports:
            for role, nodes in (
                ("out", written.get(program, [])),
                ("in", read.get(program, [])),
            ):
                for node in sorted(nodes, key=repr):
                    if node[2] == PORT_FILE:
                        self._bind_file_port(
                            program, role, node, ranges, readers, unbound
                        )
        # A dataset nothing in scope writes (an external feed) is still known
        # by the ranges its readers read, and those are what a utility step
        # has to carry: seed them too.
        for dsn, reader_nodes in readers.items():
            for node in reader_nodes:
                ranges.setdefault(dsn, set()).add((node[4], node[5]))
        return ranges, readers, unbound

    def _apply_passthrough(
        self,
        pt: Passthrough,
        ranges: dict[str, set[tuple[int | None, int | None]]],
        stopped: set[str],
        linked: set[tuple[str, str, tuple[int | None, int | None]]],
    ) -> bool:
        src = normalize_dataset(pt.input, pt.job)
        dst = normalize_dataset(pt.output, pt.job)
        if src in _NULL_DATASETS or dst in _NULL_DATASETS:
            return False
        if pt.kind == "reformat":
            if src in ranges and dst not in stopped:
                stopped.add(dst)
                self._join_caveat(
                    f"{pt.step or pt.program or 'a utility step'} reformats "
                    f"{src} into {dst}; values are not traced through it"
                )
            return False
        changed = False
        spans = ranges.get(src, set()) | ranges.get(dst, set())
        for span in sorted(spans, key=repr):
            if (src, dst, span) in linked:
                continue
            linked.add((src, dst, span))
            for dsn in (src, dst):
                if span not in ranges.setdefault(dsn, set()):
                    ranges[dsn].add(span)
                    changed = True
            kind = (
                "aggregate"
                if any(_overlaps(span, r) for r in pt.aggregate_ranges)
                else "copy"
            )
            self._add(
                ("D", src, *span),
                ("D", dst, *span),
                _EdgeInfo(
                    kind,
                    statement=f"{pt.program or 'utility'} {pt.step or ''}".strip(),
                    cross=True,
                ),
            )
        return changed

    def _propagate_passthroughs(
        self, ranges: dict[str, set[tuple[int | None, int | None]]]
    ) -> None:
        # Utility steps carry every known range across, both ways, to a
        # fixpoint (a chain SORT -> IEBGENER -> ...): a range read downstream
        # must exist upstream for a reader there to reach it.
        stopped: set[str] = set()
        linked: set[tuple[str, str, tuple[int | None, int | None]]] = set()
        changed = True
        while changed:
            changed = False
            for pt in self.passthroughs:
                if self._apply_passthrough(pt, ranges, stopped, linked):
                    changed = True

    def _connect_file_readers(
        self,
        readers: dict[str, list[NodeKey]],
        ranges: dict[str, set[tuple[int | None, int | None]]],
    ) -> None:
        for dsn, reader_nodes in readers.items():
            for node in reader_nodes:
                span = (node[4], node[5])
                self._add(
                    ("D", dsn, *span),
                    node,
                    _EdgeInfo("dataset", statement=f"DD {node[3]}", cross=True),
                )
                for other in sorted(ranges.get(dsn, set()), key=repr):
                    if other == span or not _overlaps(other, span):
                        continue
                    self._add(
                        ("D", dsn, *other),
                        node,
                        _EdgeInfo(
                            "dataset",
                            statement=f"DD {node[3]}",
                            confidence="overlap",
                            cross=True,
                        ),
                    )

    def _join_files(
        self, written: dict[str, list[NodeKey]], read: dict[str, list[NodeKey]]
    ) -> None:
        ranges, readers, unbound = self._collect_file_ports(written, read)
        self._propagate_passthroughs(ranges)
        self._connect_file_readers(readers, ranges)
        self.unjoined.extend(
            f"{u} is not bound to any dataset" for u in sorted(unbound)
        )

    def _join_sql(
        self, written: dict[str, list[NodeKey]], read: dict[str, list[NodeKey]]
    ) -> None:
        columns: set[str] = set()
        for program in self.reports:
            for node in written.get(program, []):
                if node[2] == PORT_SQL:
                    columns.add(node[3])
                    self._add(node, ("T", node[3]), _EdgeInfo("table", cross=True))
            for node in read.get(program, []):
                if node[2] == PORT_SQL:
                    columns.add(node[3])
                    self._add(("T", node[3]), node, _EdgeInfo("table", cross=True))
        # SCHEMA.TABLE.COLUMN and an unqualified TABLE.COLUMN may be one
        # column (the unqualified one resolves through CURRENT SQLID /
        # QUALIFIER at bind time, which no source says): join them both ways
        # as candidates. Two different schemas never join.
        unqualified = {c for c in columns if c.count(".") == 1}
        for column in sorted(columns):
            if column.count(".") < 2:
                continue
            short = ".".join(column.split(".")[-2:])
            if short in unqualified:
                info = _EdgeInfo(
                    "table-alias",
                    statement="schema not given",
                    confidence="candidate",
                )
                self._add(("T", column), ("T", short), info)
                self._add(("T", short), ("T", column), info)

    def _collect_linkage_params(
        self, written: dict[str, list[NodeKey]], read: dict[str, list[NodeKey]]
    ) -> tuple[dict[str, list[NodeKey]], dict[str, list[NodeKey]]]:
        # Callee parameters by "ENTRY#n", over every report.
        params_in: dict[str, list[NodeKey]] = {}
        params_out: dict[str, list[NodeKey]] = {}
        for program in self.reports:
            for node in read.get(program, []):
                if node[2] == PORT_LINKAGE:
                    params_in.setdefault(node[3], []).append(node)
            for node in written.get(program, []):
                if node[2] == PORT_LINKAGE:
                    params_out.setdefault(node[3], []).append(node)
        return params_in, params_out

    def _connect_call_direction(
        self,
        nodes: list[NodeKey],
        params: dict[str, list[NodeKey]],
        *,
        outbound: bool,
    ) -> None:
        for node in nodes:
            for param in params.get(node[3], []):
                if not _overlaps((node[4], node[5]), (param[4], param[5])):
                    continue
                exact = (node[4], node[5]) == (param[4], param[5])
                info = _EdgeInfo(
                    "call",
                    statement="CALL USING",
                    confidence="exact" if exact else "overlap",
                    cross=True,
                )
                if outbound:
                    self._add(node, param, info)
                else:
                    self._add(param, node, info)

    def _connect_opaque_callees(
        self,
        opaque: dict[tuple[str, str], tuple[list[NodeKey], list[NodeKey]]],
    ) -> None:
        for (program, callee), (sent, back) in sorted(opaque.items()):
            if callee not in self.opaque_callees:
                self.opaque_callees.append(callee)
            if not sent or not back:
                continue
            # Every argument sent reaches every argument handed back, through
            # one hub node per program and callee: sent + back edges, where an
            # edge per pair was sent x back (a 500-field record passed BY
            # REFERENCE was 250,000 edges per callee).
            hub: NodeKey = ("O", program, callee)
            info = _EdgeInfo(
                "opaque-call", statement=f"CALL {callee}", confidence="opaque"
            )
            for src in sent:
                self._add(src, hub, info)
            for dst in back:
                self._add(hub, dst, info)
        if self.opaque_callees:
            self._join_caveat(_opaque_caveat(self.opaque_callees))

    def _join_calls(
        self, written: dict[str, list[NodeKey]], read: dict[str, list[NodeKey]]
    ) -> None:
        params_in, params_out = self._collect_linkage_params(written, read)
        known_entries = {key.split("#")[0] for key in (*params_in, *params_out)}
        known_entries |= set(self.reports)
        opaque: dict[tuple[str, str], tuple[list[NodeKey], list[NodeKey]]] = {}
        for program in self.reports:
            sent = [n for n in written.get(program, []) if n[2] == PORT_CALL]
            back = [n for n in read.get(program, []) if n[2] == PORT_CALL]
            # A BY REFERENCE argument is in both lists: sent and handed back.
            for index, nodes in ((0, sent), (1, back)):
                for node in nodes:
                    callee = node[3].split("#")[0]
                    if callee in known_entries or _INTERFACE_RE.match(callee):
                        continue
                    opaque.setdefault((program, callee), ([], []))[index].append(node)
            self._connect_call_direction(sent, params_in, outbound=True)
            self._connect_call_direction(back, params_out, outbound=False)
        self._connect_opaque_callees(opaque)

    # -- queries -----------------------------------------------------------

    def _start_groups(
        self, field_name: str, programs: Sequence[str] | None
    ) -> tuple[list[list[NodeKey]], dict[str, list[str]]]:
        """The start nodes of *field_name*, one group per qualified name it
        matched (an item's own node, its occurrences and subordinate fields,
        in every program), and program -> the qualified names it matched."""
        parts = split_qualified_name(field_name)
        if not parts:
            return [], {}
        name, qualifiers = parts[0], parts[1:]
        wanted = [p.upper() for p in programs] if programs else list(self.reports)
        matched: dict[str, list[str]] = {}
        for prog in wanted:
            data = self.reports.get(prog)
            if data is None:
                continue
            # A name as a COPY ... REPLACING member spells it (``:P:-AMT``)
            # stands for the names it became in this program.
            written = data.get("written_names") or {}
            names = {name, *written.get(name, ())}
            quals = [{q, *written.get(q, ())} for q in qualifiers]
            for item in data.get("items") or []:
                qname = str(item["qualified_name"]).upper()
                segments = _DUP_SUFFIX_RE.sub("", qname).split(".")
                if qname in names or segments[-1] in names:
                    if all(q & set(segments[:-1]) for q in quals):
                        matched.setdefault(prog, []).append(qname)
        # Grouped by qualified name, not by program: a copybook field is one
        # group however many programs COPY it, so the trace count stays the
        # number of distinct fields matched.
        groups: dict[str, list[NodeKey]] = {}
        seen: set[NodeKey] = set()
        for node in (*self._out, *self._in):
            if node[0] != "P" or node[2] != ITEM or node in seen:
                continue
            owners = [
                m
                for m in matched.get(node[1], [])
                if node[3] == m or node[3].startswith((m + ".", m + "("))
            ]
            if owners:
                seen.add(node)
                # A node under two matched items (one nested in the other)
                # belongs to the closer one.
                owner = max(owners, key=len)
                groups.setdefault(owner, []).append(node)
        return (
            [sorted(groups[key], key=repr) for key in sorted(groups)],
            matched,
        )

    def impact(
        self,
        field_name: str,
        program: str | Sequence[str] | None = None,
        direction: str = "forward",
        depth: int | None = None,
    ) -> ImpactResult:
        """Everything *field_name* (in *program*, in any of several programs
        -- a copybook field lives in every program that COPYs it -- or in
        every program when None) feeds (``direction="forward"``) or is fed by
        (``"backward"``).

        ``depth`` caps the number of joins between programs (dataset, CALL,
        table) a path may cross; ``None`` follows every one.
        """
        programs = [program] if isinstance(program, str) else program
        groups, matched = self._start_groups(field_name, programs)
        starts = sorted({n for group in groups for n in group}, key=repr)
        if programs:
            label = [f"{p.upper()}:{field_name.upper()}" for p in programs]
        else:
            label = [field_name.upper()]
        # A bare name shared by several fields of one program (AMT in IN-REC
        # and OUT-REC) starts from all of them: say so, naming each (#540).
        # Computed before the no-flow return below, so an ambiguous name
        # whose matches carry no flow still gets the caveat.
        ambiguous: list[str] = []
        for prog in sorted(matched):
            names = sorted(set(matched[prog]))
            if len(names) > 1:
                ambiguous.append(
                    f"{prog}: {field_name.upper()} matches {len(names)} fields: "
                    f"{', '.join(names)}; qualify with OF to trace one"
                )
        if matched and not starts:
            # Declared, but no edge touches it: set only from literals or
            # VALUE, or only tested in a condition. That is "feeds nothing",
            # not "no such field" (which is for a name matching no item).
            # Still finalize through _finish() so program-level caveats
            # (e.g. untraced EXEC CICS / EXEC DLI flows) are preserved.
            result = ImpactResult(start=label, direction=direction, depth=depth)
            result.notes.append(
                f"{', '.join(label)}: declared, but no value flows into or out "
                "of it (only literals, VALUE clauses or conditions use it)"
            )
            result = self._finish(result, [], [], extra_programs=set(matched))
        else:
            result = self._trace(
                starts, label, direction, depth, groups, extra_programs=set(matched)
            )
        for caveat in ambiguous:
            result.ambiguous.append(caveat)
            result.caveats.insert(len(result.ambiguous) - 1, caveat)
        return result

    def impact_table(
        self, table_column: str, direction: str = "forward", depth: int | None = None
    ) -> ImpactResult:
        """``table_column`` may omit the schema (``TRANSACTION_HIST.AMOUNT``
        matches ``BANK.TRANSACTION_HIST.AMOUNT``) or give it."""
        wanted = table_column.upper()
        starts = sorted(
            {
                node
                for node in (*self._out, *self._in)
                if node[0] == "T"
                and (
                    node[1] == wanted
                    or ("." in wanted and node[1].endswith("." + wanted))
                )
            },
            key=repr,
        )
        return self._trace(starts, [wanted], direction, depth)

    def impact_dataset(
        self, dataset: str, direction: str = "forward", depth: int | None = None
    ) -> ImpactResult:
        dsn = normalize_dataset(dataset)
        starts = sorted(
            {
                node
                for node in (*self._out, *self._in)
                if node[0] == "D" and node[1] == dsn
            },
            key=repr,
        )
        return self._trace(starts, [dsn], direction, depth)

    @staticmethod
    def _describe(node: NodeKey) -> tuple[str | None, str, str]:
        """(program, field label, node kind) for a node key."""
        if node[0] == "T":
            return None, node[1], "table"
        if node[0] == "D":
            span = f"@{node[2]}+{node[3]}" if node[2] is not None else ""
            return None, f"{node[1]}{span}", "dataset"
        if node[0] == "O":
            return node[1], f"CALL {node[2]}", "call"
        _, program, kind, name, offset, length = node
        if kind == ITEM:
            return program, name, "item"
        span = f"@{offset}+{length}" if offset is not None else ""
        return program, f"{kind}:{name}{span}", "port"

    def _trace(
        self,
        starts: list[NodeKey],
        label: list[str],
        direction: str,
        depth: int | None,
        groups: list[list[NodeKey]] | None = None,
        extra_programs: set[str] | None = None,
    ) -> ImpactResult:
        """Trace from *starts*. With several *groups* (one per field a bare
        name matched), each is traced on its own, so a field one start
        reaches is a hit even when it is another start (#540)."""
        result = ImpactResult(start=label, direction=direction, depth=depth)
        if not starts:
            result.start_found = False
            result.caveats.append(f"{', '.join(label)}: no such field in any report")
            return result
        adjacency = self._out if direction == "forward" else self._in
        merged: dict[NodeKey, ImpactHit] = {}
        for group in groups if groups and len(groups) > 1 else [starts]:
            for node, hit in self._reach(group, adjacency, depth):
                old = merged.get(node)
                if old is None or len(hit.path) < len(old.path):
                    merged[node] = hit
        hits = list(merged.values())
        hits.sort(
            key=lambda h: (
                h.node_kind != "table",
                h.node_kind != "dataset",
                h.program or "",
                h.field,
            )
        )
        return self._finish(result, hits, starts, extra_programs=extra_programs)

    @staticmethod
    def _bfs_reach(
        starts: list[NodeKey],
        adjacency: dict[NodeKey, list[tuple[NodeKey, _EdgeInfo]]],
        depth: int | None,
    ) -> tuple[dict[_State, int], dict[_State, tuple[_State, _EdgeInfo]]]:
        # 0-1 BFS: stepping into a program from outside it (from a dataset or
        # table, or across a CALL) costs 1; every other step costs 0. So
        # ``depth=1`` reaches the programs one join away.
        # A state is (node, overlay class it arrived over): as in a
        # program's own summary, two alias edges of one class in a row are
        # never chained, or one field of a record would reach every other
        # field of it through an alias covering the whole record (and one
        # occurrence of a table every other through the table as a whole).
        best: dict[_State, int] = {}
        parent: dict[_State, tuple[_State, _EdgeInfo]] = {}
        queue: deque[tuple[_State, int]] = deque()
        for start in starts:
            best[(start, 0)] = 0
            queue.append(((start, 0), 0))
        while queue:
            state, cost = queue.popleft()
            if cost > best.get(state, cost):
                continue
            node, arrived = state
            for nxt, info in adjacency.get(node, []):
                overlay = overlay_class(info.kind)
                if overlay and overlay == arrived:
                    continue
                enters = nxt[0] == "P" and _node_program(node) != nxt[1]
                step = cost + (1 if enters else 0)
                if depth is not None and step > depth:
                    continue
                nstate = (nxt, overlay)
                if nstate in best and best[nstate] <= step:
                    continue
                best[nstate] = step
                parent[nstate] = (state, info)
                if enters:
                    queue.append((nstate, step))
                else:
                    queue.appendleft((nstate, step))
        return best, parent

    def _reconstruct_hit(
        self,
        node: NodeKey,
        state: _State,
        start_set: set[NodeKey],
        parent: dict[_State, tuple[_State, _EdgeInfo]],
        forward: bool,
    ) -> ImpactHit:
        program, name, kind = self._describe(node)
        path: list[Hop] = []
        chain: list[tuple[NodeKey, _EdgeInfo]] = []
        nodes: list[NodeKey] = []
        cursor = state
        while cursor[0] not in start_set or cursor[1]:
            prev, info = parent[cursor]
            if cursor[0][0] == "O":
                # An opaque callee's hub is no hop of its own: the hop
                # out of it (``opaque-call``) is the CALL, as it reads.
                cursor = prev
                continue
            chain.append((cursor[0], info))
            p, n, _ = self._describe(cursor[0])
            path.append(
                Hop(
                    p,
                    n,
                    info.kind,
                    info.line,
                    info.statement,
                    info.confidence,
                    info.origin_file,
                    info.source_window,
                    info.target_window,
                )
            )
            nodes.append(cursor[0])
            cursor = prev
        path.reverse()
        chain.reverse()
        nodes.reverse()
        path = self._with_in_place(path, nodes)
        overwritten = self._overwritten(chain, forward)
        return ImpactHit(program, name, kind, tuple(path), overwritten)

    def _reach(
        self,
        starts: list[NodeKey],
        adjacency: dict[NodeKey, list[tuple[NodeKey, _EdgeInfo]]],
        depth: int | None,
    ) -> list[tuple[NodeKey, ImpactHit]]:
        """Every node *starts* reach (other than themselves), with its path."""
        best, parent = self._bfs_reach(starts, adjacency, depth)
        # One hit per node, over its cheapest state (a plain arrival wins a
        # tie: its path has no overlay hop to explain).
        chosen: dict[NodeKey, _State] = {}
        for state, _cost in sorted(best.items(), key=lambda kv: (kv[1], kv[0][1])):
            chosen.setdefault(state[0], state)
        start_set = set(starts)
        forward = adjacency is self._out
        hits: list[tuple[NodeKey, ImpactHit]] = []
        for node, state in chosen.items():
            if node in start_set or node[0] == "O":
                continue
            _program, _name, kind = self._describe(node)
            if kind == "port" and any(
                info.cross or _node_program(nxt) != node[1]
                for nxt, info in adjacency.get(node, [])
            ):
                # A port is only worth reporting where the trail ends at it:
                # a DD no JCL binds, a CALL to nothing, a console line. A
                # join (a bound dataset, a callee in the scan) carries the
                # trail on; an edge back into the same program does not --
                # an I-O file, a BY REFERENCE argument and a LINKAGE
                # parameter are two-way ports and still trail ends (#510).
                continue
            hits.append(
                (node, self._reconstruct_hit(node, state, start_set, parent, forward))
            )
        return hits

    def _overwritten(
        self, chain: list[tuple[NodeKey, _EdgeInfo]], forward: bool
    ) -> tuple[Overwrite, ...]:
        """The overwrites between the edge a path writes each field over and
        the edge it reads the field over next. Only within one paragraph,
        where statement order is source order: across a PERFORM the order
        is unknown and nothing is claimed."""
        found: list[Overwrite] = []
        for k in range(len(chain) - 1):
            node, here = chain[k]
            _nxt, after = chain[k + 1]
            kills = self._overwrites.get(node)
            if not kills:
                continue
            # Forward, the path arrives over the write and leaves over the
            # read; backward, the other way round.
            write, read = (here, after) if forward else (after, here)
            paragraph = write.paragraph
            if not paragraph or read.paragraph != paragraph:
                continue
            for kill_paragraph, line, statement, disk_line, file in kills:
                if kill_paragraph == paragraph and (
                    write.seq_line < line < read.seq_line
                ):
                    program, field_name, _ = self._describe(node)
                    found.append(
                        Overwrite(program or "", field_name, disk_line, statement, file)
                    )
                    break
        return tuple(found)

    def _with_in_place(self, path: list[Hop], nodes: list[NodeKey]) -> list[Hop]:
        """*path* with a hop for each item it passes *through* that a
        statement changes in place (#748): ``MOVE IN TO WS`` / ``MULTIPLY
        100 BY WS`` / ``MOVE WS TO OUT`` makes OUT a computed value, not a
        copy. The change is ``exact`` when it sits between the two hops in
        the same program's lines, ``candidate`` otherwise (it may run
        before the value arrives, or only on some iterations of a loop).
        """
        if not self._in_place:
            return path
        out: list[Hop] = []
        for index, hop in enumerate(path):
            out.append(hop)
            if index + 1 >= len(path):
                break
            changes = self._in_place.get(nodes[index])
            if not changes:
                continue
            low, high = sorted((hop.line, path[index + 1].line))
            between = [c for c in changes if low < c.line < high]
            change = (between or changes)[0]
            out.append(
                Hop(
                    hop.program,
                    hop.node,
                    change.kind,
                    change.line,
                    change.statement,
                    "exact" if between else "candidate",
                    change.origin_file,
                )
            )
        return out

    def _finish(
        self,
        result: ImpactResult,
        hits: list[ImpactHit],
        starts: list[NodeKey],
        extra_programs: set[str] | None = None,
    ) -> ImpactResult:
        result.hits = hits
        reached = {h.program for h in hits if h.program}
        reached |= {s[1] for s in starts if s[0] == "P"}
        if extra_programs:
            reached |= extra_programs
        opaque = sorted(
            {
                hop.statement.removeprefix("CALL ")
                for hit in hits
                for hop in hit.path
                if hop.kind == "opaque-call"
            }
        )
        if opaque:
            result.caveats.append(
                "assumed to pass every argument it receives through to every "
                "argument it hands back (not in the scan, or not COBOL): "
                + ", ".join(opaque)
            )
        for caveat in self.caveats:
            if caveat.startswith("not in the scan"):
                continue
            duplicate = _DUPLICATE_PROGRAM.match(caveat)
            if duplicate:
                # Only a query that reaches the duplicated program can be
                # missing the flows of its other copy.
                if duplicate.group(1) in reached:
                    result.caveats.append(caveat)
                continue
            if any(caveat.startswith(f"{p}:") for p in reached):
                result.caveats.append(caveat)
            elif not any(caveat.startswith(f"{p}:") for p in self.reports):
                result.caveats.append(caveat)
        return result

    def key_relationships(self) -> list[KeyRelationship]:
        """Candidate key relationships: a value read from one dataset or
        table that is used, inside some program, to look up records or rows
        in another (``READ ... KEY``, ``RECORD KEY``, ``WHERE col = :hv``).

        This is the inference half of the test-data plan's dataset key
        relationships; every candidate names the program and line that is
        its evidence.
        """
        out: list[KeyRelationship] = []
        seen: set[tuple[str, str, str, str]] = set()
        for program, data in self.reports.items():
            # A use with a statement line first: of two pieces of evidence
            # for one candidate, READ ... KEY beats SELECT ... RECORD KEY.
            uses = sorted(
                data.get("key_uses") or [],
                key=lambda u: (not u.get("line"), u.get("line") or 0),
            )
            for use in uses:
                key_port = self._pnode(program, use["port"])
                key_labels = self._shared_labels(key_port)
                item = str(use["item"]).upper()
                starts = [
                    n
                    for n in (*self._out, *self._in)
                    if n[0] == "P"
                    and n[1] == program
                    and n[2] == ITEM
                    and (n[3] == item or n[3].startswith(item + "."))
                ]
                sources = self._local_sources(starts)
                for src in sources:
                    for src_label in self._shared_labels(src, incoming=True):
                        for key_label in key_labels:
                            if src_label == key_label:
                                continue
                            # One candidate per dataset, not per byte range:
                            # overlapping records of one file are one source.
                            sig = (src_label.split("@")[0], key_label, program, item)
                            if sig in seen:
                                continue
                            seen.add(sig)
                            out.append(
                                KeyRelationship(
                                    source=src_label,
                                    key=key_label,
                                    program=program,
                                    item=item,
                                    line=int(use.get("line") or 0),
                                    statement=use.get("statement") or "",
                                )
                            )
        return sorted(out, key=lambda k: (k.key, k.source, k.program))

    def _local_sources(self, starts: list[NodeKey]) -> list[NodeKey]:
        """Input-port nodes of the same program whose values reach *starts*."""
        found: list[NodeKey] = []
        seen = set(starts)
        queue = deque(starts)
        while queue:
            node = queue.popleft()
            for prev, info in self._in.get(node, []):
                if info.cross or prev in seen or prev[0] not in ("P", "O"):
                    continue
                seen.add(prev)
                if prev[0] == "O":
                    # Through an opaque callee to the arguments sent to it.
                    queue.append(prev)
                    continue
                if prev[2] != ITEM:
                    found.append(prev)
                    continue
                queue.append(prev)
        return found

    def _shared_labels(self, port: NodeKey, incoming: bool = False) -> list[str]:
        """The dataset/table a program port is joined to."""
        if port[2] == PORT_SQL:
            return [port[3]]
        labels: list[str] = []
        if port[2] == PORT_FILE:
            # From the dataset edges the join added, not the bindings, so a
            # graph rebuilt from stored join edges answers the same.
            span = f"@{port[4]}+{port[5]}" if port[4] is not None else ""
            neighbours = [n for n, _ in self._out.get(port, [])]
            neighbours += [n for n, _ in self._in.get(port, [])]
            for node in neighbours:
                if node[0] != "D":
                    continue
                label = f"{node[1]}{span}"
                if label not in labels:
                    labels.append(label)
            if not labels:
                span = f"@{port[4]}+{port[5]}" if port[4] is not None else ""
                labels.append(f"{port[1]}:DD {port[3]}{span}")
        return labels

    def to_dict(self) -> dict[str, Any]:
        nodes = {n for n in (*self._out, *self._in) if n[0] != "O"}
        return {
            "programs": sorted(self.reports),
            "statistics": {
                "programs": len(self.reports),
                "nodes": len(nodes),
                "edges": sum(len(v) for v in self._out.values()),
                "datasets": len({n[1] for n in nodes if n[0] == "D"}),
                "tables": len({n[1] for n in nodes if n[0] == "T"}),
            },
            "opaque_callees": sorted(self.opaque_callees),
            "unjoined": list(self.unjoined),
            "caveats": list(self.caveats),
        }


def reports_from_scan(scan: Any) -> tuple[list[dict[str, Any]], list[str]]:
    """The ``lineage`` report of every program unit in a ``scan_files``
    result run with ``ScanOptions(analyzers=("lineage",))``, and one message
    per file or unit that produced none (so a program missing from the graph
    is never mistaken for one with no flows)."""
    reports: list[dict[str, Any]] = []
    problems: list[str] = []
    for file_scan in scan.files:
        if file_scan.error is not None:
            problems.append(f"{file_scan.path}: {file_scan.error}")
            continue
        for unit in file_scan.units:
            report = unit.reports.get("lineage")
            if report is not None:
                reports.append(report)
            else:
                reason = unit.failed_analyzers.get("lineage", "no report")
                problems.append(f"{file_scan.path}: {unit.program_name}: {reason}")
    return reports, problems
