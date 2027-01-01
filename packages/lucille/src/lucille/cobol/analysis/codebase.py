"""
Whole-codebase call-graph and copybook-dependency analysis.

Every analyzer elsewhere in :mod:`lucille.cobol.analysis` is *program*-scoped:
it answers a question about one compilation unit. This module is the
cross-program one. It walks a whole tree of COBOL source, parses every file
through :mod:`lucille.cobol.batch` (parallel, with per-file fault isolation),
and aggregates the results into a single graph with two kinds of edge:

- **call edges** -- ``program A calls program B``, from static ``CALL "B"``
  and from dynamic ``CALL WS-TARGET`` resolved through
  :class:`~.value_tracker.DynamicCallAnalyzer`. A dynamic call whose value
  set that analyzer could not fully resolve still contributes its known
  targets, each marked ``resolved=False`` so the edge set is never mistaken
  for an exhaustive one. ``EXEC CICS LINK PROGRAM(...)`` and ``EXEC CICS
  XCTL PROGRAM(...)`` -- the program-to-program edges of a CICS shop -- are
  call edges too, told apart by :attr:`CallEdge.kind` (``call`` /
  ``cics-link`` / ``cics-xctl``) so ``callers_of`` and copybook-free impact
  questions see them with no extra step (#315). A quoted ``PROGRAM('X')`` is
  a static edge; a data-name operand is resolved through the same
  :class:`~.value_tracker.DynamicCallAnalyzer` value set a dynamic CALL
  gets, or reported unresolved. ``FUNCTION name(...)`` invoking a
  user-defined function the caller's REPOSITORY paragraph declares is a
  ``function`` edge to that FUNCTION-ID unit.
- **copy edges** -- ``program A copies member X``, and ``member X copies
  member Y`` for nested copybooks. A DB2 ``EXEC SQL INCLUDE X END-EXEC`` is
  a copy edge too, with the same ``COPY`` label and the same unresolved-member
  reporting: it is how SQLCA and DCLGEN members are normally pulled in, so
  leaving it out made "what uses this DCLGEN?" answer nothing (#295). The
  output does not say which of the two produced an edge. An INCLUDE of
  ``SQLCA`` or ``SQLDA`` that is not on the path is not reported unresolved,
  since the precompiler supplies those, and neither is a ``COPY`` of the CICS
  members ``DFHAID`` or ``DFHBMSCA``. These are collected by re-scanning each
  source with :func:`~lucille.cobol.preprocess.copy_statement_parser.extract_copy_statements`
  rather than from an expanded parse, because expansion *consumes* the COPY
  statement and discards exactly the edge we are after. Members are resolved
  to real files through the same :class:`~lucille.cobol.preprocess.path_resolver.PathResolver`
  the expander uses, so a nested chain is followed to its leaves and a
  circular pair (``A COPY B``, ``B COPY A``) is reported, not looped on.

Two rules hold throughout:

1. **A quiet report is never a complete one.** A file that would not parse
   lands in :attr:`CodebaseGraph.errors` (and still contributes its COPY
   edges, since the COPY scan does not need a successful parse); a COPY
   whose member is not on the search path, a dynamic CALL with no resolvable
   target, a duplicate ``PROGRAM-ID``, a file holding several program units
   -- each lands in :attr:`CodebaseGraph.unresolved` with a reason. Nothing
   is dropped silently.
2. **Determinism.** The same tree produces byte-identical ``to_dict()``,
   ``to_dot()`` and ``to_mermaid()`` output. Files are parsed in sorted
   order, every emitted list is sorted, and no ``ProcessPoolExecutor``
   completion order reaches the output.

Example::

    from lucille.cobol.analysis.codebase import (
        CodebaseGraphBuilder,
        CopybookImpactAnalyzer,
    )

    graph = CodebaseGraphBuilder(
        copybook_paths=["./copybooks"]
    ).build_from_directory("./src")

    graph.callers_of("VALIDATE")      # who calls it
    graph.programs_using("CUSTOMER")  # who would a change to CUSTOMER.cpy hit
    graph.cycles()                    # mutually recursive program groups
    print(graph.to_mermaid())

    impact = CopybookImpactAnalyzer(graph).analyze("CUSTOMER")
    impact.chains                     # ["PROG1", "OUTER", "CUSTOMER"], ...
"""

from __future__ import annotations

import dataclasses
import os
import re
from collections.abc import Callable, Iterable, Sequence
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from lucille.core.lines import split_source_lines
from lucille.core.source_io import read_source

from .._facts_cache import FactsCache, directory_stamps, stamp
from .._source_text.columns import is_fixed_comment_line
from ..batch import BatchResult, parse_files, parse_files_with_copybooks
from ..layout.copybook import parse_copybook_records
from ..models.data_items import CobolDataItem
from ..models.program import CobolProgram
from ..models.statements.base import CobolStatement
from ..models.statements.call import CallStatement, EntryStatement
from ..models.walk import own_statements
from ..parsers.statements.ibm_exec_statements import ExecCicsStatement
from ..preprocess import PreprocessingError
from ..preprocess._system_copybooks import (
    SYSTEM_COPYBOOKS,
    with_system_copybooks,
)
from ..preprocess.copy_statement_parser import extract_copy_statements
from ..preprocess.copybook_expander import read_program_source
from ..preprocess.models import CopybookSearchPath
from ..preprocess.path_resolver import PathResolver, may_be_program
from ._codebase_jcl import (
    JCL_EDGE_EXECUTES,
    JCL_EDGE_READS_DATASET,
    JCL_EDGE_WRITES_DATASET,
    DatasetNode,
    JclEdge,
    JobNode,
    StepNode,
    collect_jcl_graph,
)
from ._names import callee_names
from .caveats import error_caveats, merge_caveats
from .language_env_analyzer import function_references
from .value_tracker import DynamicCallAnalyzer

__all__ = [
    "JCL_EDGE_EXECUTES",
    "JCL_EDGE_READS_DATASET",
    "JCL_EDGE_WRITES_DATASET",
    "CallEdge",
    "CodebaseGraph",
    "CodebaseGraphBuilder",
    "CopyEdge",
    "CopybookImpactAnalyzer",
    "DatasetNode",
    "ImpactReport",
    "JclEdge",
    "JobNode",
    "ProgramNode",
    "StepNode",
]

#: Members the DB2 precompiler supplies itself. An ``EXEC SQL INCLUDE`` of one
#: that is not on the copybook path is normal, not a gap: it still gets its
#: edge, but no ``unresolved`` note. This is narrower than the copybook
#: expander, which lets *every* unresolvable INCLUDE through silently: here a
#: missing DCLGEN is still a gap worth reporting, and so is a COPY of either.
_PRECOMPILER_MEMBERS = frozenset({"SQLCA", "SQLDA"})

#: Members the CICS libraries supply (DFHAID, DFHBMSCA): a ``COPY`` of one
#: that is not on the path is normal too -- it gets its edge, no note -- and
#: the parse expands it from the bundled stand-in.
_CICS_SUPPLIED_MEMBERS = SYSTEM_COPYBOOKS

#: File extensions :meth:`CodebaseGraphBuilder.build_from_directory` treats as
#: COBOL program source. Matched case-insensitively.
DEFAULT_PROGRAM_EXTENSIONS: tuple[str, ...] = (".cbl", ".cob", ".cobol")

#: Suffixes stripped from a member name given as a file name ("CUSTOMER.cpy"
#: and "CUSTOMER" address the same member).
_MEMBER_SUFFIXES = frozenset({".cpy", ".copy", ".cbl", ".cob", ".cobol"})

#: Files parsed per batch. Facts are extracted and the ASTs dropped between
#: chunks so a multi-thousand-file tree never has every AST live at once.
_DEFAULT_CHUNK_SIZE = 200

#: What the parser names a program whose PROGRAM-ID it could not read.
_UNNAMED_PROGRAM = "UNKNOWN"

#: :attr:`CallEdge.kind` values. ``call`` is a COBOL ``CALL``; the CICS kinds
#: are ``EXEC CICS LINK`` (returns to the linking program) and ``EXEC CICS
#: XCTL`` (transfers control for good -- the linking program is gone).
CALL_KIND_CALL = "call"
CALL_KIND_CICS_LINK = "cics-link"
CALL_KIND_CICS_XCTL = "cics-xctl"
#: ``FUNCTION name(...)`` invoking a user-defined function (a FUNCTION-ID
#: unit, Enterprise COBOL 6.4) the caller's REPOSITORY paragraph declares.
CALL_KIND_FUNCTION = "function"

#: CICS commands that name another program to run, by :attr:`CallEdge.kind`.
_CICS_TRANSFER_KINDS = {"LINK": CALL_KIND_CICS_LINK, "XCTL": CALL_KIND_CICS_XCTL}

#: A data-item declaration (level number, then name) whose name carries a
#: REPLACING placeholder: IBM ``:TAG:`` (``05 :Q:-AMT PIC 9(5).``) or a
#: parenthesised one (``05 (9999-)LONGUEUR-MOD PIC S9(4) COMP.``).
_PLACEHOLDER_DECLARATION = re.compile(
    r"(?:^|\s)\d{1,2}\s+([^\s.]*(?::[A-Z0-9_-]+:|\([A-Z0-9_-]*[A-Z-][A-Z0-9_-]*\))[^\s.]*)",
    re.IGNORECASE,
)

#: Below this many files the sequential fast path in :func:`parse_files` beats
#: paying process-spawn cost.
_PARALLEL_THRESHOLD = 8


# ---------------------------------------------------------------------------
# Naming helpers
# ---------------------------------------------------------------------------


def _normalize_program_name(name: str) -> str:
    """Canonical form of a program name: unquoted, stripped, uppercased."""
    text = name.strip()
    if len(text) >= 2 and text[0] == text[-1] and text[0] in "\"'":
        text = text[1:-1]
    return text.strip().upper()


def _nested_in(unit: Any) -> Any:
    """The PROGRAM unit *unit* is nested in, or None for an outermost or
    stacked program and for an object-oriented unit (#532)."""
    if getattr(unit, "unit_kind", "PROGRAM") != "PROGRAM":
        return None
    enclosing = getattr(unit, "enclosing_program", None)
    if enclosing is None or getattr(enclosing, "unit_kind", "PROGRAM") != "PROGRAM":
        return None
    return enclosing


def program_graph_ids(units: Iterable[Any], path: str) -> dict[int, str]:
    """Each unit's program id in the graph, keyed by ``id(unit)``.

    A nested program is not in the global namespace: only programs of its
    own compilation unit can CALL it, so its id is qualified by the programs
    it is nested in (``OUTER/INNER``), and a CALL reaches it only when
    COBOL scope says so (#532). An outermost or stacked unit keeps its
    PROGRAM-ID (or, with none, the file name's).
    """
    ids: dict[int, str] = {}
    for unit in units:
        declared = _normalize_program_name(unit.program_name or "")
        named = bool(declared) and declared != _UNNAMED_PROGRAM
        program_id = declared if named else _program_id_from_path(path)
        enclosing = _nested_in(unit)
        if enclosing is not None and id(enclosing) in ids:
            program_id = f"{ids[id(enclosing)]}/{program_id}"
        ids[id(unit)] = program_id
    return ids


def _normalize_member(name: str) -> str:
    """Canonical form of a copybook member name.

    Accepts a bare member (``CUSTOMER``), a file name (``CUSTOMER.cpy``) or a
    full path (``./copybooks/CUSTOMER.cpy``) so a CLI can pass through
    whatever the user typed.
    """
    text = name.strip().strip("\"'").strip()
    if not text:
        return ""
    base = os.path.basename(text.replace("\\", "/"))
    stem, ext = os.path.splitext(base)
    if ext.lower() in _MEMBER_SUFFIXES and stem:
        base = stem
    return base.upper()


def _normalize_library(name: str | None) -> str | None:
    """A ``COPY ... OF/IN`` library name, unquoted (None when absent).

    Case is kept: the resolver matches it against a directory name, as the
    expander does.
    """
    if name is None:
        return None
    text = name.strip().strip("\"'").strip()
    return text or None


def _program_id_from_path(path: str) -> str:
    """Fallback program id for a file whose PROGRAM-ID could not be read."""
    return Path(path).stem.upper() or "UNKNOWN"


# ---------------------------------------------------------------------------
# Graph elements
# ---------------------------------------------------------------------------


@dataclass
class ProgramNode:
    """One program unit found in the tree.

    Attributes:
        program_id: The ``PROGRAM-ID``, uppercased. For a file that would not
            parse this is the file stem instead (recorded as such in
            :attr:`CodebaseGraph.unresolved`).
        path: The file the unit was found in.
        calls: Program ids this unit CALLs, LINKs or XCTLs to -- static
            targets plus every resolved dynamic target. Sorted, deduplicated.
        copies: Copybook members this unit COPYs *directly*. Sorted,
            deduplicated.
        parse_failed: True when the file produced no AST; ``calls`` is then
            empty and unknown, not empty and known.
        entries: The alternate ``ENTRY 'name'`` names the unit declares,
            uppercased and sorted: a ``CALL 'name'`` reaches this program
            (#521).
    """

    program_id: str
    path: str
    calls: list[str] = field(default_factory=list)
    copies: list[str] = field(default_factory=list)
    parse_failed: bool = False
    entries: list[str] = field(default_factory=list)

    def to_dict(self) -> dict[str, Any]:
        out: dict[str, Any] = {
            "program_id": self.program_id,
            "path": self.path,
            "calls": list(self.calls),
            "copies": list(self.copies),
            "parse_failed": self.parse_failed,
        }
        if self.entries:
            out["entries"] = list(self.entries)
        return out


@dataclass(frozen=True)
class CallEdge:
    """A ``caller CALLs callee`` edge between two programs.

    ``resolved`` is False when the target came from a dynamic CALL whose
    possible-value set :class:`~.value_tracker.DynamicCallAnalyzer` marked
    incomplete: the edge is real, but the *set* of edges from that call site
    is not exhaustive.

    ``kind`` says how control reaches the callee: ``call`` (a COBOL
    ``CALL``), ``cics-link`` (``EXEC CICS LINK PROGRAM``) or ``cics-xctl``
    (``EXEC CICS XCTL PROGRAM``). ``is_dynamic`` means the same for all
    three: the target came from a data-name, not a literal.
    """

    caller: str
    callee: str
    is_dynamic: bool = False
    resolved: bool = True
    kind: str = CALL_KIND_CALL
    #: The alternate ``ENTRY`` name the CALL used when it reached *callee*
    #: through one rather than through its PROGRAM-ID (#521).
    entry: str | None = None

    def to_dict(self) -> dict[str, Any]:
        out: dict[str, Any] = {
            "caller": self.caller,
            "callee": self.callee,
            "is_dynamic": self.is_dynamic,
            "resolved": self.resolved,
            "kind": self.kind,
        }
        if self.entry is not None:
            out["entry"] = self.entry
        return out

    def _sort_key(self) -> tuple[str, str, str, bool, bool, str]:
        return (
            self.caller,
            self.callee,
            self.kind,
            self.is_dynamic,
            self.resolved,
            self.entry or "",
        )


def _nearest_order() -> bool:
    """Whether ``LUCILLE_COPYBOOK_ORDER=nearest`` ranks namesakes by nearness
    to the program (the resolver reads the same variable)."""
    return os.environ.get("LUCILLE_COPYBOOK_ORDER", "") == "nearest"


@dataclass(frozen=True)
class CopyEdge:
    """A ``COPY`` dependency edge.

    ``program`` is a program id for a direct edge and the *outer member name*
    for a nested one (``nested=True``), which is what makes a chain such as
    ``PROG1 -> OUTER -> INNER`` walkable in either direction.

    ``library`` is the ``OF``/``IN`` qualifier the COPY statement named, and
    ``parent_path`` (nested edges only) is the file of the outer member. Two
    libraries can each hold a member of one name, so a member name alone does
    not say which file a chain runs through; ``path`` / ``parent_path`` do.

    ``origin`` (nested edges, ``LUCILLE_COPYBOOK_ORDER=nearest`` only) is the
    program the chain was resolved for: one outer file can lead to a
    different inner file per program, so a chain only joins edges of its own
    program (:meth:`_is_parent`).
    """

    program: str
    member: str
    path: str | None = None
    nested: bool = False
    library: str | None = None
    parent_path: str | None = None
    origin: str | None = None

    def to_dict(self) -> dict[str, Any]:
        return {
            "program": self.program,
            "source": self.program,
            "source_kind": "copybook" if self.nested else "program",
            "member": self.member,
            "path": self.path,
            "nested": self.nested,
            "library": self.library,
            "parent_path": self.parent_path,
            **({"origin": self.origin} if self.origin else {}),
        }

    def _sort_key(self) -> tuple[bool, str, str, str, str, str, str]:
        return (
            self.nested,
            self.program,
            self.member,
            self.path or "",
            self.library or "",
            self.parent_path or "",
            self.origin or "",
        )

    def _is_parent(self, parent: CopyEdge) -> bool:
        """Whether *parent* is the edge that pulled in the member this one is
        nested in -- by name, and by file once this edge knows its parent's.

        A nested edge with a ``parent_path`` came from reading that resolved
        file, so an unresolved edge of the same name is never its parent. Only
        a hand-built edge without ``parent_path`` matches by name alone.
        """
        if parent.member != self.program:
            return False
        if self.origin is not None:
            # resolved for one program: its own chain only
            theirs = parent.origin if parent.nested else parent.program
            if theirs is not None and theirs != self.origin:
                return False
        if self.parent_path is None:
            return True
        return parent.path == self.parent_path


# ---------------------------------------------------------------------------
# The graph
# ---------------------------------------------------------------------------


@dataclass
class _EdgeIndex:
    """:class:`CodebaseGraph`'s edges by endpoint (#55)."""

    #: Copies of the edge lists the index was built from.
    calls: list[CallEdge]
    copies: list[CopyEdge]
    callers: dict[str, set[str]]
    callees: dict[str, set[str]]
    #: member name -> every COPY edge that names it, direct and nested
    by_member: dict[str, list[CopyEdge]]

    @classmethod
    def build(
        cls,
        call_edges: list[CallEdge],
        copy_edges: list[CopyEdge],
    ) -> _EdgeIndex:
        callers: dict[str, set[str]] = {}
        callees: dict[str, set[str]] = {}
        for call in call_edges:
            callers.setdefault(call.callee, set()).add(call.caller)
            callees.setdefault(call.caller, set()).add(call.callee)
        by_member: dict[str, list[CopyEdge]] = {}
        for copy in copy_edges:
            by_member.setdefault(copy.member, []).append(copy)
        return cls(list(call_edges), list(copy_edges), callers, callees, by_member)


@dataclass
class GraphPart:
    """What one file contributes to a :class:`CodebaseGraph`
    (:meth:`CodebaseGraphBuilder.absorb`), picklable, so a file's part can be
    computed in a worker process or kept between builds while the file is
    unchanged."""

    path: str
    nodes: list[ProgramNode] = field(default_factory=list)
    call_edges: list[CallEdge] = field(default_factory=list)
    copy_edges: list[CopyEdge] = field(default_factory=list)
    unresolved: list[str] = field(default_factory=list)
    errors: list[dict[str, Any]] = field(default_factory=list)
    #: The program ids found in the file, outermost first; None when the
    #: parse result was missing, ``[]`` for a path that does not exist.
    unit_ids: list[str] | None = None
    #: The PROGRAM-IDs it declares, for the duplicate check across files.
    declared: list[str] = field(default_factory=list)
    #: (member, line) of each COPY written in the file.
    copy_sites: list[tuple[str, int]] = field(default_factory=list)


@dataclass
class CodebaseGraph:
    """The aggregated dependency graph for a whole tree of COBOL source."""

    programs: list[ProgramNode] = field(default_factory=list)
    call_edges: list[CallEdge] = field(default_factory=list)
    copy_edges: list[CopyEdge] = field(default_factory=list)
    unresolved: list[str] = field(default_factory=list)
    errors: list[dict[str, Any]] = field(default_factory=list)
    #: Program file -> ``(member, line)`` of each COPY / EXEC SQL INCLUDE
    #: statement written in it, in source order: where a change to a member
    #: lands in each program. Not part of :meth:`to_dict`.
    copy_sites: dict[str, list[tuple[str, int]]] = field(default_factory=dict)
    jobs: list[JobNode] = field(default_factory=list)
    steps: list[StepNode] = field(default_factory=list)
    datasets: list[DatasetNode] = field(default_factory=list)
    jcl_edges: list[JclEdge] = field(default_factory=list)

    @property
    def _has_jcl(self) -> bool:
        return bool(
            self.jobs
            or self.steps
            or self.datasets
            or self.jcl_edges
            or self.__dict__.get("_jcl_attached")
        )

    def attach_jcl(
        self,
        jcl_paths: Iterable[str | os.PathLike[str]],
        *,
        proc_paths: Sequence[str | os.PathLike[str]] = (),
    ) -> CodebaseGraph:
        """Parse JCL decks and attach job, step, and dataset nodes and edges."""
        data = collect_jcl_graph(jcl_paths, proc_paths=proc_paths)
        self.jobs = sorted([*self.jobs, *data.jobs], key=JobNode._sort_key)
        self.steps = sorted([*self.steps, *data.steps], key=StepNode._sort_key)
        self.datasets = _merge_datasets(self.datasets, data.datasets)
        self.jcl_edges = sorted({*self.jcl_edges, *data.edges}, key=JclEdge._sort_key)
        self.unresolved = sorted({*self.unresolved, *data.unresolved})
        existing_errors = list(self.errors)
        for err in data.errors:
            if err not in existing_errors:
                existing_errors.append(err)
        self.errors = sorted(
            existing_errors, key=lambda e: (str(e["path"]), str(e["error"]))
        )
        self.__dict__["_jcl_attached"] = True
        return self

    def jobs_running(self, program_id: str) -> list[str]:
        """Sorted job names whose steps execute *program_id*."""
        wanted = _normalize_program_name(program_id)
        return sorted({step.job_name for step in self.steps if wanted in step.programs})

    def steps_for_dataset(self, dataset: str) -> dict[str, list[str]]:
        """``{"readers": [...], "writers": [...]}`` step ids for *dataset*."""
        wanted = dataset.strip().upper()
        for node in self.datasets:
            if node.name == wanted:
                return {"readers": list(node.readers), "writers": list(node.writers)}
        return {"readers": [], "writers": []}

    # -- indexes ----------------------------------------------------------

    def _index(self) -> _EdgeIndex:
        """The edge lists indexed once, so the queries below cost the
        degree of what they ask about, not a scan of every edge (#55).
        Rebuilt when either list differs from the copy the index was built
        from; comparing an unchanged list stops at each element's identity,
        a pointer compare in C, far cheaper than the scan it saves."""
        index: _EdgeIndex | None = self.__dict__.get("_edge_index")
        if (
            index is None
            or index.calls != self.call_edges
            or index.copies != self.copy_edges
        ):
            index = _EdgeIndex.build(self.call_edges, self.copy_edges)
            self.__dict__["_edge_index"] = index
        return index

    def __getstate__(self) -> dict[str, Any]:
        state = dict(self.__dict__)
        state.pop("_edge_index", None)
        return state

    # -- queries ----------------------------------------------------------

    @property
    def program_ids(self) -> list[str]:
        """Every distinct program id in the tree, sorted."""
        return sorted({p.program_id for p in self.programs})

    @property
    def members(self) -> list[str]:
        """Every distinct copybook member referenced, sorted."""
        names: set[str] = set()
        for edge in self.copy_edges:
            names.add(edge.member)
            if edge.nested:
                names.add(edge.program)
        return sorted(names)

    def callers_of(self, program_id: str) -> list[str]:
        """Programs that CALL, LINK or XCTL to *program_id*, sorted and
        deduplicated."""
        wanted = _normalize_program_name(program_id)
        return sorted(self._index().callers.get(wanted, ()))

    def callees_of(self, program_id: str) -> list[str]:
        """Programs *program_id* CALLs, LINKs or XCTLs to, sorted and
        deduplicated."""
        wanted = _normalize_program_name(program_id)
        return sorted(self._index().callees.get(wanted, ()))

    def programs_using(self, member: str, *, transitive: bool = True) -> list[str]:
        """Programs that COPY *member*.

        With ``transitive=True`` (the default) a program that COPYs an outer
        member which itself COPYs *member* is included. Circular COPY chains
        are walked once, not looped on.
        """
        wanted = _normalize_member(member)
        if not wanted:
            return []
        index = self._index()
        edges = index.by_member.get(wanted, [])
        direct = sorted({e.program for e in edges if not e.nested})
        if not transitive:
            return direct

        # Walk up edge by edge rather than name by name: a nested edge reaches
        # only the programs whose COPY resolved to the *file* it sits in, not
        # every program copying some member of that name (#351).
        found: set[str] = set(direct)
        queue: list[CopyEdge] = [e for e in edges if e.nested]
        seen: set[CopyEdge] = set(queue)
        while queue:
            child = queue.pop()
            # A parent copies the member this edge sits in (_is_parent).
            for edge in index.by_member.get(child.program, ()):
                if not child._is_parent(edge):
                    continue
                if edge.nested:
                    if edge not in seen:
                        seen.add(edge)
                        queue.append(edge)
                else:
                    found.add(edge.program)
        return sorted(found)

    def _call_adjacency(self) -> dict[str, set[str]]:
        adjacency: dict[str, set[str]] = {}
        for edge in self.call_edges:
            if edge.kind == CALL_KIND_CICS_XCTL:
                continue
            adjacency.setdefault(edge.caller, set()).add(edge.callee)
            adjacency.setdefault(edge.callee, set())
        return adjacency

    @staticmethod
    def _pop_cycle_component(
        node: str,
        stack: list[str],
        on_stack: set[str],
        adjacency: dict[str, set[str]],
    ) -> list[str] | None:
        component: list[str] = []
        while True:
            member = stack.pop()
            on_stack.discard(member)
            component.append(member)
            if member == node:
                break
        if len(component) > 1 or node in adjacency.get(node, set()):
            return sorted(component)
        return None

    def cycles(self) -> list[list[str]]:
        """Call cycles between programs.

        Each entry is one strongly connected component of the call graph --
        the sorted membership of a mutually recursive group (or a single
        program that CALLs itself). A component with more than two members
        may contain several elementary cycles; they are reported as the one
        group they form, which is both bounded and deterministic.

        ``EXEC CICS XCTL`` edges are left out: XCTL ends the transferring
        program, so ``MENU XCTL ORDER``, ``ORDER XCTL MENU`` is the ordinary
        CICS menu loop, not recursion. ``LINK`` edges stay in -- a LINKed
        program returns, so a LINK cycle nests like a CALL cycle does.
        """
        adjacency = self._call_adjacency()

        # Iterative Tarjan: a deep call chain must not blow the Python stack.
        index_of: dict[str, int] = {}
        low_of: dict[str, int] = {}
        on_stack: set[str] = set()
        stack: list[str] = []
        counter = 0
        components: list[list[str]] = []

        for root in sorted(adjacency):
            if root in index_of:
                continue
            work: list[tuple[str, list[str], int]] = [
                (root, sorted(adjacency[root]), 0)
            ]
            index_of[root] = low_of[root] = counter
            counter += 1
            stack.append(root)
            on_stack.add(root)

            while work:
                node, successors, position = work[-1]
                if position < len(successors):
                    work[-1] = (node, successors, position + 1)
                    successor = successors[position]
                    if successor not in index_of:
                        index_of[successor] = low_of[successor] = counter
                        counter += 1
                        stack.append(successor)
                        on_stack.add(successor)
                        work.append((successor, sorted(adjacency[successor]), 0))
                    elif successor in on_stack:
                        low_of[node] = min(low_of[node], index_of[successor])
                    continue

                work.pop()
                if work:
                    parent = work[-1][0]
                    low_of[parent] = min(low_of[parent], low_of[node])
                if low_of[node] == index_of[node]:
                    component = self._pop_cycle_component(
                        node, stack, on_stack, adjacency
                    )
                    if component is not None:
                        components.append(component)

        return sorted(components)

    def _transitive_copies_by_program(self) -> dict[str, list[str]]:
        """Each program's direct and transitively nested copybook members, sorted."""
        direct_by_prog: dict[str, list[CopyEdge]] = {}
        nested_by_parent: dict[str, list[CopyEdge]] = {}
        for edge in self.copy_edges:
            if edge.nested:
                nested_by_parent.setdefault(edge.program, []).append(edge)
            else:
                direct_by_prog.setdefault(edge.program, []).append(edge)
        result: dict[str, list[str]] = {}
        for prog in self.programs:
            if prog.program_id in result:
                continue
            members: set[str] = set(prog.copies)
            queue: list[CopyEdge] = list(direct_by_prog.get(prog.program_id, ()))
            seen: set[CopyEdge] = set(queue)
            while queue:
                parent = queue.pop()
                members.add(parent.member)
                for child in nested_by_parent.get(parent.member, ()):
                    if child._is_parent(parent) and child not in seen:
                        seen.add(child)
                        queue.append(child)
            result[prog.program_id] = sorted(members)
        return result

    # -- serialization ----------------------------------------------------

    def to_dict(self) -> dict[str, Any]:
        """Serializable form. Byte-identical for the same input tree."""
        cycles = self.cycles()
        transitive = self._transitive_copies_by_program()
        summary: dict[str, Any] = {
            "program_count": len(self.programs),
            "call_edge_count": len(self.call_edges),
            "copy_edge_count": len(self.copy_edges),
            "member_count": len(self.members),
            "cycle_count": len(cycles),
            "unresolved_count": len(self.unresolved),
            "error_count": len(self.errors),
        }
        payload: dict[str, Any] = {
            "programs": [
                {
                    **p.to_dict(),
                    "transitive_copies": transitive.get(p.program_id, list(p.copies)),
                }
                for p in self.programs
            ],
            "call_edges": [e.to_dict() for e in self.call_edges],
            "copy_edges": [e.to_dict() for e in self.copy_edges],
            "cycles": cycles,
            "unresolved": list(self.unresolved),
            "errors": [dict(e) for e in self.errors],
            "caveats": merge_caveats(self.unresolved, error_caveats(self.errors)),
            "summary": summary,
        }
        if self._has_jcl:
            payload["jobs"] = [j.to_dict() for j in self.jobs]
            payload["steps"] = [s.to_dict() for s in self.steps]
            payload["datasets"] = [d.to_dict() for d in self.datasets]
            payload["jcl_edges"] = [e.to_dict() for e in self.jcl_edges]
            summary["job_count"] = len(self.jobs)
            summary["step_count"] = len(self.steps)
            summary["dataset_count"] = len(self.datasets)
            summary["jcl_edge_count"] = len(self.jcl_edges)
        return payload

    # -- rendering --------------------------------------------------------

    def _render_nodes(self) -> tuple[list[str], list[str], list[str]]:
        """``(program ids, external callee ids, member names)``, each sorted."""
        program_ids = self.program_ids
        known = set(program_ids)
        external_set = {e.callee for e in self.call_edges if e.callee not in known}
        external_set.update(
            e.target
            for e in self.jcl_edges
            if e.kind == JCL_EDGE_EXECUTES and e.target not in known
        )
        return program_ids, sorted(external_set), self.members

    def _failed_ids(self) -> set[str]:
        return {p.program_id for p in self.programs if p.parse_failed}

    def _rendered_copy_edges(self) -> list[CopyEdge]:
        """Copy edges as the diagrams draw them: one per (program, member,
        nested), since a diagram has one node per member *name* and two
        libraries' members of one name would otherwise draw an edge twice."""
        seen: set[tuple[str, str, bool]] = set()
        edges: list[CopyEdge] = []
        for edge in self.copy_edges:
            key = (edge.program, edge.member, edge.nested)
            if key not in seen:
                seen.add(key)
                edges.append(edge)
        return edges

    def _diagram_ids(
        self, programs: list[str], external: list[str], members: list[str]
    ) -> _NodeIds:
        return _NodeIds.for_nodes(
            programs,
            external,
            members,
            jobs=sorted({j.job_name for j in self.jobs}),
            steps=sorted({s.step_id for s in self.steps}),
            datasets=sorted({d.name for d in self.datasets}),
        )

    def _append_jcl_mermaid(self, lines: list[str], ids: _NodeIds) -> None:
        for job_name in sorted({j.job_name for j in self.jobs}):
            lines.append(f'    {ids.job(job_name)}{{{{"{_mermaid_label(job_name)}"}}}}')
        for step_id in sorted({s.step_id for s in self.steps}):
            lines.append(f'    {ids.step(step_id)}("{_mermaid_label(step_id)}")')
        for dataset in self.datasets:
            lines.append(
                f'    {ids.dataset(dataset.name)}[("{_mermaid_label(dataset.name)}")]'
            )
        seen_job_steps: set[tuple[str, str]] = set()
        for step in self.steps:
            pair = (step.job_name, step.step_id)
            if pair not in seen_job_steps:
                seen_job_steps.add(pair)
                lines.append(
                    f'    {ids.job(step.job_name)} -->|"step"| {ids.step(step.step_id)}'
                )
        for edge in self.jcl_edges:
            label = _mermaid_label(_jcl_edge_label(edge))
            if edge.kind == JCL_EDGE_EXECUTES:
                lines.append(
                    f'    {ids.step(edge.source)} -->|"{label}"| {ids.program(edge.target)}'
                )
            elif edge.kind == JCL_EDGE_READS_DATASET:
                lines.append(
                    f'    {ids.step(edge.source)} -.->|"{label}"| {ids.dataset(edge.target)}'
                )
            else:
                lines.append(
                    f'    {ids.step(edge.source)} -->|"{label}"| {ids.dataset(edge.target)}'
                )

    def _append_jcl_dot_nodes(self, lines: list[str], ids: _NodeIds) -> None:
        for job_name in sorted({j.job_name for j in self.jobs}):
            lines.append(
                f"    {ids.job(job_name)} [label={_dot_str(job_name)},"
                ' shape=folder, fillcolor="#d1e7dd", fontcolor="#000000"];'
            )
        for step_id in sorted({s.step_id for s in self.steps}):
            lines.append(
                f"    {ids.step(step_id)} [label={_dot_str(step_id)},"
                ' shape=box, style="filled,rounded", fillcolor="#e2d9f3",'
                ' fontcolor="#000000"];'
            )
        for dataset in self.datasets:
            lines.append(
                f"    {ids.dataset(dataset.name)} [label={_dot_str(dataset.name)},"
                ' shape=cylinder, fillcolor="#fce8d5", fontcolor="#000000"];'
            )

    def _append_jcl_dot_edges(self, lines: list[str], ids: _NodeIds) -> None:
        seen_job_steps: set[tuple[str, str]] = set()
        for step in self.steps:
            pair = (step.job_name, step.step_id)
            if pair not in seen_job_steps:
                seen_job_steps.add(pair)
                lines.append(
                    f'    {ids.job(step.job_name)} -> {ids.step(step.step_id)} [label="step"];'
                )
        for edge in self.jcl_edges:
            label = _dot_str(_jcl_edge_label(edge))
            if edge.kind == JCL_EDGE_EXECUTES:
                lines.append(
                    f"    {ids.step(edge.source)} -> {ids.program(edge.target)}"
                    f" [label={label}];"
                )
            elif edge.kind == JCL_EDGE_READS_DATASET:
                lines.append(
                    f"    {ids.step(edge.source)} -> {ids.dataset(edge.target)}"
                    f" [label={label}, style=dashed];"
                )
            else:
                lines.append(
                    f"    {ids.step(edge.source)} -> {ids.dataset(edge.target)}"
                    f" [label={label}];"
                )

    def to_mermaid(self) -> str:
        """Render the graph as a Mermaid ``flowchart LR``.

        Node ids are sanitized the way :mod:`lucille.cobol.generators.flowchart`
        sanitizes them -- COBOL names are full of hyphens, which Mermaid reads
        as an arrow fragment rather than as part of an identifier.
        """
        programs, external, members = self._render_nodes()
        failed = self._failed_ids()
        ids = self._diagram_ids(programs, external, members)

        lines: list[str] = ["flowchart LR"]
        for pid in programs:
            label = f"{pid} (unparsed)" if pid in failed else pid
            lines.append(f'    {ids.program(pid)}["{_mermaid_label(label)}"]')
        for pid in external:
            lines.append(
                f'    {ids.program(pid)}(["{_mermaid_label(pid)} (external)"])'
            )
        for member in members:
            lines.append(f'    {ids.member(member)}[/"{_mermaid_label(member)}"/]')

        for edge in self.call_edges:
            label = _mermaid_label(_call_edge_label(edge))
            # Quoted label text: an unquoted "(" inside a Mermaid `|label|`
            # is read by the flowchart lexer as the start of a node shape,
            # not as literal text -- "CALL (dynamic)" breaks parsing bare.
            lines.append(
                f'    {ids.program(edge.caller)} -->|"{label}"|'
                f" {ids.program(edge.callee)}"
            )
        for copy_edge in self._rendered_copy_edges():
            source = (
                ids.member(copy_edge.program)
                if copy_edge.nested
                else ids.program(copy_edge.program)
            )
            label = _mermaid_label("COPY (nested)" if copy_edge.nested else "COPY")
            lines.append(f'    {source} -.->|"{label}"| {ids.member(copy_edge.member)}')

        if self.jobs or self.steps or self.datasets or self.jcl_edges:
            self._append_jcl_mermaid(lines, ids)

        if len(lines) == 1:
            lines.append('    EMPTY["No programs found"]')
        return "\n".join(lines)

    def to_dot(self) -> str:
        """Render the graph as a Graphviz DOT digraph.

        Ids are sanitized and every label is quoted, so a hyphenated COBOL
        name (illegal as a bare DOT identifier) survives intact.
        """
        programs, external, members = self._render_nodes()
        failed = self._failed_ids()
        ids = self._diagram_ids(programs, external, members)

        lines: list[str] = ["digraph codebase {"]
        lines.append("    rankdir=LR;")
        lines.append('    node [fontname="Courier New", fontsize=10, style=filled];')
        lines.append('    edge [fontname="Courier New", fontsize=9];')
        lines.append("")

        for pid in programs:
            fill = "#f8d7da" if pid in failed else "#cfe2ff"
            label = _dot_str(pid)
            if pid in failed:
                # The "\n" line break is DOT escape syntax and must reach the
                # output as-is: passed through _dot_str it became "\\n",
                # which Graphviz renders as a literal backslash-n (#274).
                label = f'{label[:-1]}\\n(unparsed)"'
            lines.append(
                f"    {ids.program(pid)} [label={label},"
                f' shape=box, fillcolor="{fill}", fontcolor="#000000"];'
            )
        for pid in external:
            lines.append(
                f"    {ids.program(pid)} [label={_dot_str(pid)},"
                ' shape=ellipse, fillcolor="#e9ecef", fontcolor="#000000"];'
            )
        for member in members:
            lines.append(
                f"    {ids.member(member)} [label={_dot_str(member)},"
                ' shape=note, fillcolor="#fff3cd", fontcolor="#000000"];'
            )
        if self.jobs or self.steps or self.datasets:
            self._append_jcl_dot_nodes(lines, ids)

        if programs or external or members or self.jobs or self.steps or self.datasets:
            lines.append("")
        else:
            lines.append('    EMPTY [label="No programs found"];')

        for edge in self.call_edges:
            attrs = f"label={_dot_str(_call_edge_label(edge))}"
            if not edge.resolved:
                attrs += ', style=dotted, color="#b02a37"'
            lines.append(
                f"    {ids.program(edge.caller)} ->"
                f" {ids.program(edge.callee)} [{attrs}];"
            )
        for copy_edge in self._rendered_copy_edges():
            source = (
                ids.member(copy_edge.program)
                if copy_edge.nested
                else ids.program(copy_edge.program)
            )
            label = "COPY (nested)" if copy_edge.nested else "COPY"
            lines.append(
                f"    {source} -> {ids.member(copy_edge.member)}"
                f" [label={_dot_str(label)}, style=dashed];"
            )
        if self.steps or self.jcl_edges:
            self._append_jcl_dot_edges(lines, ids)

        lines.append("}")
        return "\n".join(lines)


# ---------------------------------------------------------------------------
# Rendering helpers (same conventions as generators/flowchart.py)
# ---------------------------------------------------------------------------


def _merge_datasets(
    existing: Sequence[DatasetNode], incoming: Sequence[DatasetNode]
) -> list[DatasetNode]:
    """Merge two lists of :class:`DatasetNode` by name, sorted."""
    readers: dict[str, set[str]] = {}
    writers: dict[str, set[str]] = {}
    for node in [*existing, *incoming]:
        readers.setdefault(node.name, set()).update(node.readers)
        writers.setdefault(node.name, set()).update(node.writers)
    return [
        DatasetNode(
            name=name,
            is_temporary=name.startswith("&&"),
            readers=sorted(readers.get(name, ())),
            writers=sorted(writers.get(name, ())),
        )
        for name in sorted(set(readers) | set(writers))
    ]


def _jcl_edge_label(edge: JclEdge) -> str:
    if edge.kind == JCL_EDGE_EXECUTES:
        return f"{edge.kind} ({edge.launcher})" if edge.launcher else edge.kind
    return f"{edge.kind} ({edge.ddname})" if edge.ddname else edge.kind


def _sanitize_id(name: str) -> str:
    """Every character outside ``[A-Za-z0-9_]`` becomes ``_``.

    Mirrors :func:`lucille.cobol.generators.flowchart._sanitize_id`; kept local
    so this analyzer does not import the generators package (which pulls in
    the whole fixture-generation stack) just to render two diagrams.
    """
    safe = re.sub(r"[^A-Za-z0-9_]", "_", name)
    if safe and safe[0].isdigit():
        safe = "N_" + safe
    return safe or "UNKNOWN"


class _NodeIds:
    """One diagram's mapping from a program or member name to a unique id.

    ``_sanitize_id`` is lossy: ``PAY#01`` / ``PAY@01`` / ``PAY$01`` and
    ``PAY-RTN`` / ``PAY_RTN`` all collide, which merged distinct programs
    into one node and drew false self-calls (#494, the codebase-graph twin
    of #266's ``flowchart._IdAllocator``). Every declaration and every edge
    endpoint asks this for its id, so one name always gets one id and two
    names never share one; a collision gets a numeric suffix (``P_PAY_01``,
    ``P_PAY_01_2``), and a diagram without collisions is unchanged.
    """

    def __init__(self) -> None:
        self._ids: dict[tuple[str, str], str] = {}
        self._taken: set[str] = set()

    @classmethod
    def for_nodes(
        cls,
        programs: list[str],
        external: list[str],
        members: list[str],
        *,
        jobs: Sequence[str] = (),
        steps: Sequence[str] = (),
        datasets: Sequence[str] = (),
    ) -> _NodeIds:
        """Pre-allocated in declaration order: known programs keep the
        plain id over an external callee or a member of a colliding name."""
        ids = cls()
        for pid in [*programs, *external]:
            ids.program(pid)
        for member in members:
            ids.member(member)
        for job_name in jobs:
            ids.job(job_name)
        for step_id in steps:
            ids.step(step_id)
        for dataset_name in datasets:
            ids.dataset(dataset_name)
        return ids

    def program(self, name: str) -> str:
        return self._get("P_", name)

    def member(self, name: str) -> str:
        return self._get("C_", name)

    def job(self, name: str) -> str:
        return self._get("J_", name)

    def step(self, name: str) -> str:
        return self._get("S_", name)

    def dataset(self, name: str) -> str:
        return self._get("D_", name)

    def _get(self, prefix: str, name: str) -> str:
        key = (prefix, name)
        found = self._ids.get(key)
        if found is not None:
            return found
        base = prefix + _sanitize_id(name)
        chosen = base
        suffix = 2
        while chosen in self._taken:
            chosen = f"{base}_{suffix}"
            suffix += 1
        self._taken.add(chosen)
        self._ids[key] = chosen
        return chosen


def _mermaid_label(text: str) -> str:
    """Escape what Mermaid mangles inside a quoted label.

    ``"`` breaks the quoted-string lexer outright and its ``#quot;`` entity is
    not decoded on the SVG-text path, so it becomes an apostrophe; ``<``/``>``
    are silently swallowed by the label sanitizer unless entity-escaped.
    Same treatment as ``flowchart._escape_mermaid_label``.
    """
    return text.replace('"', "'").replace("<", "#lt;").replace(">", "#gt;")


def _dot_str(text: str) -> str:
    """Wrap *text* in double quotes, escaping backslashes and quotes."""
    escaped = text.replace("\\", "\\\\").replace('"', '\\"')
    return f'"{escaped}"'


def _call_edge_label(edge: CallEdge) -> str:
    verb = {
        CALL_KIND_CICS_LINK: "CICS LINK",
        CALL_KIND_CICS_XCTL: "CICS XCTL",
        CALL_KIND_FUNCTION: "FUNCTION",
    }.get(edge.kind, "CALL")
    if edge.entry is not None:
        verb = f"{verb} ENTRY {edge.entry}"
    if not edge.is_dynamic:
        return verb
    return f"{verb} (dynamic)" if edge.resolved else f"{verb} (dynamic, partial)"


# ---------------------------------------------------------------------------
# Builder
# ---------------------------------------------------------------------------


def _file_stamp(path: str) -> Any:

    return stamp(path)


def _part_from_cache(held: Any, path: str) -> GraphPart | None:
    """The :class:`GraphPart` a cache entry holds for *path*, or None: no
    entry, an entry of another shape, or one stored under another spelling
    of the path (the part's notes and nodes quote the spelling)."""
    if not isinstance(held, dict) or held.get("path") != path:
        return None
    try:
        return GraphPart(
            path=path,
            nodes=[ProgramNode(**node) for node in held["nodes"]],
            call_edges=[CallEdge(**edge) for edge in held["call_edges"]],
            copy_edges=[CopyEdge(**edge) for edge in held["copy_edges"]],
            unresolved=[str(note) for note in held["unresolved"]],
            errors=[dict(error) for error in held["errors"]],
            unit_ids=held["unit_ids"],
            declared=list(held["declared"]),
            copy_sites=[(str(m), int(line)) for m, line in held["copy_sites"]],
        )
    except (KeyError, TypeError, ValueError):
        return None


def _respelled(part: GraphPart, spelled: str) -> GraphPart:
    """*part* as :meth:`CodebaseGraphBuilder.absorb` gives it for the same
    file under the path *spelled*: the path is in the part, in its nodes and
    quoted in its notes."""
    if part.path == spelled:
        return part
    return dataclasses.replace(
        part,
        path=spelled,
        nodes=[
            dataclasses.replace(node, path=spelled) if node.path == part.path else node
            for node in part.nodes
        ],
        unresolved=[note.replace(part.path, spelled) for note in part.unresolved],
    )


def graph_part_to_json(part: GraphPart) -> dict[str, Any]:
    """*part* as a JSON value (:func:`graph_part_from_json` reads it back)."""
    return dataclasses.asdict(part)


def graph_part_from_json(held: Any) -> GraphPart | None:
    """The :class:`GraphPart` that :func:`graph_part_to_json` wrote, or None
    when *held* is not one."""
    if not isinstance(held, dict):
        return None
    return _part_from_cache(held, str(held.get("path")))


class CodebaseGraphBuilder:
    """Builds a :class:`CodebaseGraph` from a set of COBOL source files.

    Args:
        copybook_paths: Directories to resolve COPY members against. Without
            them COPY edges are still emitted (the member names are in the
            source), but no member is resolved to a file and no *nested*
            COPY can be followed -- which is said once in
            :attr:`CodebaseGraph.unresolved` rather than left to be guessed.
        workers: Worker processes for the batch parse. ``None`` (default)
            lets small runs stay sequential and larger ones use every core.
            Ignored when ``copybook_paths`` is set, since copybook expansion
            runs in-process to share its caches.
        chunk_size: Files parsed per batch before their ASTs are dropped.
        encoding: Source encoding, passed through to the batch parser and to
            the COPY scan. None (default) detects it per file, the way a
            copybook's is detected (#522).
        debug_lines: Compile fixed-format debugging lines (``D`` in column
            7) as code, so a CALL written on one is an edge.
        cache_dir: A directory for :class:`~lucille.cobol._facts_cache.FactsCache`.
            :meth:`build` then keeps each file's :class:`GraphPart` there and
            parses, on the next build, only the files that changed (or whose
            copybooks or copybook directories did). None (the default) parses
            every file on every build.
    """

    def __init__(
        self,
        *,
        copybook_paths: list[str] | None = None,
        workers: int | None = None,
        chunk_size: int = _DEFAULT_CHUNK_SIZE,
        encoding: str | None = None,
        debug_lines: bool = False,
        cache_dir: str | None = None,
        jcl_paths: Sequence[str | os.PathLike[str]] | None = None,
        proc_paths: Sequence[str | os.PathLike[str]] | None = None,
    ) -> None:
        self.copybook_paths: list[str] = with_system_copybooks(
            list(copybook_paths or [])
        )
        self.debug_lines = debug_lines
        self.cache_dir = cache_dir
        self.workers = workers
        self.chunk_size = max(1, chunk_size)
        self.encoding = encoding
        self.jcl_paths: list[str] = [str(p) for p in (jcl_paths or ())]
        self.proc_paths: list[str] = [str(p) for p in (proc_paths or ())]
        self._resolver: PathResolver | None = None
        if self.copybook_paths:
            self._resolver = PathResolver(
                CopybookSearchPath(directories=list(self.copybook_paths))
            )
        # (member as written, library) -> resolved file path (None when
        # unresolved). The library is part of the key: COPY REC OF LIBA and
        # COPY REC OF LIBB are two different files (#351). The member is the
        # COPY text as written, not the normalized graph key: the expander
        # resolves `COPY ordrec.` / `COPY "sub/REC.cpy"` as written (#580).
        self._member_paths: dict[tuple[str, str | None, str | None], str | None] = {}
        # (member as written, library, nearest origin) -> why it could not be resolved
        self._member_failures: dict[tuple[str, str | None, str | None], str] = {}
        # (member, referrer) pairs already reported unresolved this build, so
        # a COPY and an INCLUDE of one missing member give one note, not two
        self._reported_failures: set[tuple[str, str]] = set()
        # resolved file path -> its own direct (member name, library, is EXEC
        # SQL INCLUDE, member as written), sorted
        self._member_copies: dict[str, list[tuple[str, str | None, bool, str]]] = {}
        # program file -> (member, line) of each COPY written in it
        self._copy_sites: dict[str, list[tuple[str, int]]] = {}
        #: The copybook folders' stamps, worked out once per build: every
        #: part stored carries them, and a folder's listing is not cheap.
        self._copybook_stamps: dict[str, Any] | None = None

    # -- public API -------------------------------------------------------

    def build(self, paths: list[str]) -> CodebaseGraph:
        """Build the graph for *paths* (files; directories are ignored)."""
        files = self._normalize_paths(paths)
        if self.cache_dir:
            return self._build_cached(files)
        return self.build_from_results(
            files,
            (
                result
                for chunk in self._chunks(files)
                for result in self._parse_chunk(chunk)
            ),
        )

    def _build_cached(self, files: list[str]) -> CodebaseGraph:
        """:meth:`build` with :attr:`cache_dir`: the part of a file nothing
        it was read from has changed in comes from the cache, the others are
        parsed and stored. Each part is absorbed on its own (a failure note
        another file already gave is not left out of it), so a stored part is
        the same whichever files were parsed beside it; :meth:`assemble`
        drops the repeats."""

        cache = self._cache(self.cache_dir or "")
        self.begin_build()
        parts: dict[str, GraphPart] = {}
        for path in files:
            held = _part_from_cache(cache.get(path), path)
            if held is not None:
                parts[path] = held
        stale = [path for path in files if path not in parts]
        for chunk in self._chunks(stale):
            own = {path: _file_stamp(path) for path in chunk}
            for result in self._parse_chunk(chunk):
                self._reported_failures = set()
                part = self.absorb(result)
                parts[part.path] = part
                self._store_part(cache, part, own.get(part.path))
        for path in stale:
            if path not in parts:
                self._reported_failures = set()
                parts[path] = self.absorb_missing(path)
        return self.assemble(parts[path] for path in files)

    def _cache(self, directory: str) -> FactsCache:
        """The parts kept under *directory* for this builder's settings."""
        return FactsCache(
            directory,
            "graph",
            (tuple(self.copybook_paths), self.encoding, self.debug_lines),
        )

    def keep(self, cache_dir: str, part: GraphPart, *, spelled: str, own: Any) -> bool:
        """Keep *part* in *cache_dir* as the part of *spelled*, another
        spelling of its file's path, so a :meth:`build` with that
        ``cache_dir`` and this builder's settings that is given the file as
        *spelled* does not parse it. For a caller that absorbed the file's
        own parse (:meth:`absorb`) under the path it knows the file by.
        *own* is the file's stamp from before that parse. False when
        nothing was kept: a part with errors is computed again by the build.

        The caller answers for its parse being the one :meth:`build` makes
        (the same copybook paths, encoding and debugging lines, no other
        setting that changes what is parsed)."""
        if part.errors or own is None:
            return False
        self._store_part(self._cache(cache_dir), _respelled(part, spelled), own)
        return True

    def _store_part(self, cache: Any, part: GraphPart, own: Any) -> None:
        """Keep *part* while its file (stamped *own* before the parse), the
        copybooks it reached and the copybook directories stay as they are.
        A part with errors is computed again next time."""

        if part.errors or own is None:
            return
        stamps = {part.path: own}
        for edge in part.copy_edges:
            for name in (edge.path, edge.parent_path):
                if name is not None and name not in stamps:
                    stamps[name] = stamp(name)
        if self._copybook_stamps is None:
            self._copybook_stamps = directory_stamps(self.copybook_paths)
        stamps.update(self._copybook_stamps)
        cache.put(part.path, dataclasses.asdict(part), stamps)

    def build_from_results(
        self, paths: list[str], results: Iterable[BatchResult]
    ) -> CodebaseGraph:
        """Build the graph for *paths* from parses the caller already made.

        *results* holds one :class:`BatchResult` per path, with the same
        spelling of the path, and is consumed one at a time: a generator that
        parses on demand keeps a single AST live, as :meth:`build` does. For
        a caller with its own parse settings (the MCP server's ``>>DEFINE``
        symbols and cache) that must not parse every file a second time.
        COPY edges still come from each file's raw text, here.
        """
        self.begin_build()
        files = self._normalize_paths(paths)
        parts = [self.absorb(batch_result) for batch_result in results]
        absorbed = {part.path for part in parts}
        parts += [self.absorb_missing(path) for path in files if path not in absorbed]
        return self.assemble(parts)

    def begin_build(self) -> None:
        """Forget what the previous build resolved: a copybook edited between
        two builds on one long-lived builder must not serve the previous
        build's chain. :meth:`build_from_results` calls it; a caller driving
        :meth:`absorb` / :meth:`assemble` itself calls it first."""
        self._member_paths = {}
        self._member_failures = {}
        self._reported_failures = set()
        self._member_copies = {}
        self._copy_sites = {}
        self._copybook_stamps = None

    def absorb(self, batch_result: BatchResult, *, context: Any = None) -> GraphPart:
        """What one file adds to the graph: its program nodes and CALL edges
        from the parse, and its COPY edges from its raw text. Parts of
        different files are independent (each may come from another process)
        and :meth:`assemble` joins them. *context* is the parse's shared
        root ``ProgramContext`` when the caller has one: the value tracker
        runs for the units are then the ones already built, not fresh
        ones per unit."""
        path = str(batch_result.path)
        part = GraphPart(path=path)
        units_by_path: dict[str, list[str]] = {}
        self._absorb_parse(
            batch_result,
            part.nodes,
            part.call_edges,
            part.unresolved,
            part.errors,
            units_by_path,
            part.declared,
            context,
        )
        part.unit_ids = units_by_path.get(path)
        if not (part.unit_ids == [] and not os.path.exists(path)):
            self._collect_copy_edges(
                path,
                units_by_path.get(path, [_program_id_from_path(path)]),
                part.nodes,
                part.copy_edges,
                part.unresolved,
                part.errors,
            )
        part.copy_sites = list(self._copy_sites.get(path, []))
        return part

    def absorb_missing(self, path: str) -> GraphPart:
        """The part of a file no parse result came back for: its COPY edges
        only, attributed to the program its file name suggests."""
        part = GraphPart(path=path)
        self._collect_copy_edges(
            path,
            [_program_id_from_path(path)],
            part.nodes,
            part.copy_edges,
            part.unresolved,
            part.errors,
        )
        part.copy_sites = list(self._copy_sites.get(path, []))
        return part

    def assemble(self, parts: Iterable[GraphPart]) -> CodebaseGraph:
        """The graph of every file's :meth:`absorb` part, in the order given
        (the first file declaring a PROGRAM-ID is the one a duplicate is
        reported against)."""
        nodes: list[ProgramNode] = []
        call_edges: list[CallEdge] = []
        copy_edges: list[CopyEdge] = []
        unresolved: list[str] = []
        errors: list[dict[str, Any]] = []
        copy_sites: dict[str, list[tuple[str, int]]] = {}
        seen_program_ids: dict[str, str] = {}
        for part in parts:
            nodes += part.nodes
            call_edges += part.call_edges
            copy_edges += part.copy_edges
            unresolved += part.unresolved
            errors += [e for e in part.errors if e not in errors]
            if part.copy_sites:
                copy_sites[part.path] = list(part.copy_sites)
            for program_id in part.declared:
                previous = seen_program_ids.get(program_id)
                if previous is not None and previous != part.path:
                    # A nested id is qualified by its outermost program's, so
                    # a nested ERRHAND in PGMA and one in PGMB never collide.
                    unresolved.append(
                        f"duplicate PROGRAM-ID {program_id} in {previous} and "
                        f"{part.path}: call edges to it cannot be attributed "
                        "to one file"
                    )
                else:
                    seen_program_ids[program_id] = part.path

        if not self.copybook_paths:
            unresolved.append(
                "no copybook search path configured: COPY members were not "
                "resolved to files and nested COPY chains were not followed"
            )

        call_edges = self._resolve_entry_names(nodes, call_edges, unresolved)

        for node in nodes:
            node.calls = sorted(set(node.calls))
            node.copies = sorted(set(node.copies))

        graph = CodebaseGraph(
            programs=sorted(nodes, key=lambda n: (n.program_id, n.path)),
            call_edges=sorted(set(call_edges), key=CallEdge._sort_key),
            copy_edges=sorted(set(copy_edges), key=CopyEdge._sort_key),
            unresolved=sorted(set(unresolved)),
            errors=sorted(errors, key=lambda e: (str(e["path"]), str(e["error"]))),
            copy_sites=copy_sites,
        )
        if self.jcl_paths:
            self.attach_jcl(graph, self.jcl_paths, proc_paths=self.proc_paths)
        return graph

    def attach_jcl(
        self,
        graph: CodebaseGraph,
        jcl_paths: Iterable[str | os.PathLike[str]],
        *,
        proc_paths: Sequence[str | os.PathLike[str]] = (),
    ) -> CodebaseGraph:
        """Parse *jcl_paths* and attach job/step/dataset nodes and edges to *graph*."""
        return graph.attach_jcl(jcl_paths, proc_paths=proc_paths or self.proc_paths)

    @staticmethod
    def _resolve_entry_names(
        nodes: list[ProgramNode],
        call_edges: list[CallEdge],
        unresolved: list[str],
    ) -> list[CallEdge]:
        """Send a CALL to an alternate ``ENTRY`` name to the program that
        declares it, keeping the name on the edge (#521).

        A PROGRAM-ID wins over an ENTRY name of the same spelling. An ENTRY
        name two programs declare is left as written and, when something
        CALLs it, reported like a duplicate PROGRAM-ID.
        """
        program_ids = {node.program_id for node in nodes}
        owners: dict[str, set[tuple[str, str]]] = {}
        for node in nodes:
            for entry in node.entries:
                if entry not in program_ids:
                    owners.setdefault(entry, set()).add((node.program_id, node.path))
        if not owners:
            return call_edges
        resolved: list[CallEdge] = []
        for edge in call_edges:
            owner = owners.get(edge.callee)
            if not owner or edge.kind != CALL_KIND_CALL:
                resolved.append(edge)
                continue
            if len({program for program, _ in owner}) > 1:
                where = " and ".join(sorted(path for _, path in owner))
                unresolved.append(
                    f"duplicate ENTRY {edge.callee} in {where}: call edges to it "
                    "cannot be attributed to one program"
                )
                resolved.append(edge)
                continue
            (program, _), *_ = owner
            resolved.append(
                CallEdge(
                    caller=edge.caller,
                    callee=program,
                    is_dynamic=edge.is_dynamic,
                    resolved=edge.resolved,
                    kind=edge.kind,
                    entry=edge.callee,
                )
            )
            for node in nodes:
                if node.program_id == edge.caller and edge.callee in node.calls:
                    node.calls = [
                        program if callee == edge.callee else callee
                        for callee in node.calls
                    ]
        return resolved

    def build_from_directory(
        self,
        root: str,
        *,
        extensions: tuple[str, ...] = DEFAULT_PROGRAM_EXTENSIONS,
    ) -> CodebaseGraph:
        """Build the graph for every COBOL source file under *root*.

        Raises:
            NotADirectoryError: if *root* is not an existing directory. A
                mistyped root must not read as "a codebase with no programs".
        """
        root_path = Path(root)
        if not root_path.is_dir():
            raise NotADirectoryError(f"not a directory: {root}")

        wanted = {
            (ext if ext.startswith(".") else f".{ext}").lower() for ext in extensions
        }
        found: list[str] = []
        for dirpath, dirnames, filenames in os.walk(root_path):
            dirnames.sort()
            for filename in sorted(filenames):
                if Path(filename).suffix.lower() in wanted:
                    found.append(str(Path(dirpath) / filename))
        return self.build([p for p in found if may_be_program(p)])

    # -- internals --------------------------------------------------------

    @staticmethod
    def _normalize_paths(paths: list[str]) -> list[str]:
        """Sorted, de-duplicated file paths (duplicates are parsed once)."""
        seen: set[str] = set()
        unique: list[str] = []
        for raw in sorted(str(p) for p in paths):
            key = os.path.abspath(raw)
            if key in seen:
                continue
            seen.add(key)
            # ``str(Path(...))`` is the spelling ``BatchResult.path`` comes
            # back with (``./PROG.cbl`` -> ``PROG.cbl``); keying on the raw
            # spelling instead left the parsed units unmatched and every
            # COPY edge attributed to a phantom program named after the file.
            unique.append(str(Path(raw)))
        return unique

    def _chunks(self, files: list[str]) -> list[list[str]]:
        return [
            files[i : i + self.chunk_size]
            for i in range(0, len(files), self.chunk_size)
        ]

    def _parse_chunk(self, chunk: list[str]) -> list[BatchResult]:
        """Parse one chunk, in input order, with per-file fault isolation."""
        if self.copybook_paths:
            return parse_files_with_copybooks(
                chunk,
                copybook_paths=list(self.copybook_paths),
                encoding=self.encoding,
                debug_lines=self.debug_lines,
                # One missing member must not cost the file every other
                # expansion; the graph reports the member itself.
                skip_missing_copybooks=True,
            )
        workers = self.workers
        if workers is None and len(chunk) < _PARALLEL_THRESHOLD:
            workers = 1
        return parse_files(
            chunk,
            workers=workers,
            encoding=self.encoding,
            debug_lines=self.debug_lines,
        )

    @staticmethod
    def _absorb_missing_ast(
        batch_result: BatchResult,
        path: str,
        parse_errors: list[Any],
        nodes: list[ProgramNode],
        unresolved: list[str],
        errors: list[dict[str, Any]],
        units_by_path: dict[str, list[str]],
    ) -> None:
        if not os.path.exists(path):
            # A mistyped path is an input error, not a program that failed to
            # parse: no phantom node named after it (#325).
            errors.append({"path": path, "error": "no such file or directory"})
            unresolved.append(
                f"{path}: no such file or directory; it is not in the graph"
            )
            units_by_path[path] = []
            return
        reason = batch_result.read_error or (
            str(parse_errors[0]) if parse_errors else "no AST produced"
        )
        errors.append({"path": path, "error": reason})
        fallback = _program_id_from_path(path)
        unresolved.append(
            f"{path}: not parsed ({reason}); its CALL edges are unknown and "
            f"its program id is assumed from the file name ({fallback})"
        )
        units_by_path[path] = [fallback]
        nodes.append(ProgramNode(program_id=fallback, path=path, parse_failed=True))

    @staticmethod
    def _record_parse_diagnostics(
        path: str,
        parse_result: Any,
        parse_errors: list[Any],
        unresolved: list[str],
        errors: list[dict[str, Any]],
    ) -> None:
        for warning in parse_result.warnings if parse_result is not None else []:
            if str(warning).startswith("Lossy decode of "):
                # Bytes the encoding could not map are U+FFFD in the parse
                # (#522): a name or literal there may be wrong.
                unresolved.append(f"{path}: {warning}")

        if parse_errors:
            # COLLECT_ALL always hands back *some* AST, so a file full of
            # garbage arrives here rather than above. Its parse errors are
            # recorded per file all the same -- "it produced a node" is not
            # the same claim as "its edges are complete".
            errors.append(
                {
                    "path": path,
                    "error": (
                        f"{len(parse_errors)} parse error(s); first: {parse_errors[0]}"
                    ),
                }
            )
            unresolved.append(
                f"{path}: parsed with {len(parse_errors)} error(s); "
                "some CALL/COPY edges in this file may be missing"
            )

    def _absorb_unit_statement(
        self,
        owner: Any,
        statement: Any,
        program_id: str,
        path: str,
        node: ProgramNode,
        call_edges: list[CallEdge],
        unresolved: list[str],
        scoped: Callable[[str], str],
        trackers: dict[int, DynamicCallAnalyzer],
        user_functions: dict[int, frozenset[str]],
        context: Any = None,
    ) -> None:
        tracker = trackers.get(id(owner))
        declared_functions = user_functions.get(id(owner))
        if declared_functions is None:
            declared_functions = user_functions[id(owner)] = frozenset(
                owner.user_function_names()
            )
        if declared_functions:
            self._absorb_function_references(
                statement, program_id, node, call_edges, declared_functions
            )
        if isinstance(statement, EntryStatement) and statement.entry_name:
            entry = _normalize_program_name(statement.entry_name)
            if entry and entry not in node.entries:
                node.entries.append(entry)
                node.entries.sort()
        if isinstance(statement, CallStatement):
            self._absorb_call(
                statement,
                program_id,
                path,
                node,
                call_edges,
                unresolved,
                scoped,
            )
        elif (
            isinstance(statement, ExecCicsStatement)
            and statement.cics_command in _CICS_TRANSFER_KINDS
        ):
            if tracker is None and "PROGRAM" not in statement.literal_options:
                tracker = trackers[id(owner)] = (
                    context.unit(owner).dynamic_calls
                    if context is not None
                    else DynamicCallAnalyzer()
                )
                if context is None:
                    tracker.analyze(owner)
            self._absorb_cics_transfer(
                statement,
                program_id,
                path,
                node,
                call_edges,
                unresolved,
                tracker,
            )

    def _absorb_unit(
        self,
        unit: Any,
        path: str,
        graph_ids: dict[int, str],
        parse_errors: list[Any],
        nodes: list[ProgramNode],
        call_edges: list[CallEdge],
        unresolved: list[str],
        unit_ids: list[str],
        declared_ids: list[str],
        context: Any = None,
    ) -> None:
        program_id = graph_ids[id(unit)]
        declared = _normalize_program_name(unit.program_name or "")
        named = bool(declared) and declared != _UNNAMED_PROGRAM
        if not named:
            unresolved.append(
                f"{path}: no PROGRAM-ID could be read; the program id is "
                f"assumed from the file name ({program_id})"
            )

        def scoped(callee: str) -> str:
            target = unit.nested_program_called(callee)
            return graph_ids.get(id(target), callee) if target else callee

        unit_ids.append(program_id)
        declared_ids.append(program_id)

        node = ProgramNode(
            program_id=program_id,
            path=path,
            # No PROGRAM-ID *and* parse errors: nothing usable came out of
            # this file, whatever the parser managed to hand back.
            parse_failed=bool(parse_errors) and not named,
        )
        # Built on first need: only a CICS transfer through a data-name
        # asks for the unit's tracked values.
        trackers: dict[int, DynamicCallAnalyzer] = {}
        user_functions: dict[int, frozenset[str]] = {}
        for owner, statement in _node_statements(unit):
            self._absorb_unit_statement(
                owner,
                statement,
                program_id,
                path,
                node,
                call_edges,
                unresolved,
                scoped,
                trackers,
                user_functions,
                context,
            )
        nodes.append(node)

    def _absorb_parse(
        self,
        batch_result: BatchResult,
        nodes: list[ProgramNode],
        call_edges: list[CallEdge],
        unresolved: list[str],
        errors: list[dict[str, Any]],
        units_by_path: dict[str, list[str]],
        declared_ids: list[str],
        context: Any = None,
    ) -> None:
        path = str(batch_result.path)
        parse_result = batch_result.result
        ast = parse_result.ast if parse_result is not None else None
        parse_errors = list(parse_result.errors) if parse_result is not None else []

        if ast is None:
            self._absorb_missing_ast(
                batch_result,
                path,
                parse_errors,
                nodes,
                unresolved,
                errors,
                units_by_path,
            )
            return

        self._record_parse_diagnostics(
            path, parse_result, parse_errors, unresolved, errors
        )

        units = ast.program_units()
        unit_ids: list[str] = []
        for unit in units:
            # Outermost first, so a contained unit's own data pool wins for
            # its own dynamic calls (the outer pass sees it first, the inner
            # pass rewrites it with the narrower, correct scope).
            if context is not None:
                _ = context.unit(unit).dynamic_calls
            else:
                DynamicCallAnalyzer().analyze(unit)

        # Only a PROGRAM-ID (outermost, nested or stacked) or a CLASS-ID is a
        # graph node: a FACTORY / OBJECT paragraph or a METHOD-ID cannot be
        # the target of a CALL, so it is never a program id. What such a
        # member unit CALLs is its class's (#500).
        graph_ids = program_graph_ids(units, path)
        for unit in [u for u in units if u.unit_kind not in _OO_MEMBER_KINDS]:
            self._absorb_unit(
                unit,
                path,
                graph_ids,
                parse_errors,
                nodes,
                call_edges,
                unresolved,
                unit_ids,
                declared_ids,
                context,
            )

        units_by_path[path] = unit_ids

    @staticmethod
    def _absorb_call(
        statement: CallStatement,
        program_id: str,
        path: str,
        node: ProgramNode,
        call_edges: list[CallEdge],
        unresolved: list[str],
        scoped: Callable[[str], str] | None = None,
    ) -> None:
        """One CALL's edges. *scoped* maps a target name to the graph id of
        the nested program COBOL scope says it reaches (#532), or returns
        the name unchanged for a separately compiled program."""
        target = statement.called_program or ""
        line = statement.location.line if statement.location else 0

        if not statement.is_dynamic:
            callee = _normalize_program_name(target)
            if not callee:
                unresolved.append(
                    f"{path}: {program_id}: CALL at line {line} has no target name"
                )
                return
            if scoped is not None:
                callee = scoped(callee)
            node.calls.append(callee)
            call_edges.append(CallEdge(caller=program_id, callee=callee))
            return

        values = sorted(callee_names(statement.possible_values))
        if scoped is not None:
            values = sorted({scoped(value) for value in values})
        incomplete = bool(statement.get_metadata("possible_values_incomplete"))

        if not values:
            unresolved.append(
                f"{path}: {program_id}: dynamic CALL {target} at line {line}: "
                "no possible target could be resolved, so its call edges are missing"
            )
            return

        if incomplete:
            unresolved.append(
                f"{path}: {program_id}: dynamic CALL {target} at line {line}: "
                f"{len(values)} target(s) resolved but the value set is not "
                "exhaustive; further call edges may exist"
            )
        for callee in values:
            node.calls.append(callee)
            call_edges.append(
                CallEdge(
                    caller=program_id,
                    callee=callee,
                    is_dynamic=True,
                    resolved=not incomplete,
                )
            )

    @staticmethod
    def _absorb_function_references(
        statement: CobolStatement,
        program_id: str,
        node: ProgramNode,
        call_edges: list[CallEdge],
        declared: frozenset[str],
    ) -> None:
        """A ``function`` edge per user-defined function *statement* invokes."""
        for name in function_references(statement, declared):
            if name in declared:
                node.calls.append(name)
                call_edges.append(
                    CallEdge(caller=program_id, callee=name, kind=CALL_KIND_FUNCTION)
                )

    @staticmethod
    def _absorb_cics_transfer(
        statement: ExecCicsStatement,
        program_id: str,
        path: str,
        node: ProgramNode,
        call_edges: list[CallEdge],
        unresolved: list[str],
        tracker: DynamicCallAnalyzer | None,
    ) -> None:
        """One ``EXEC CICS LINK`` / ``XCTL`` statement's edges (#315).

        ``PROGRAM('X')`` is a static edge. ``PROGRAM(WS-PGM)`` takes the
        values :class:`~.value_tracker.DynamicCallAnalyzer` tracked for
        ``WS-PGM``, exactly as ``CALL WS-PGM`` would; with none, the
        statement is reported unresolved rather than dropped.
        """
        command = statement.cics_command
        kind = _CICS_TRANSFER_KINDS[command]
        line = statement.location.line if statement.location else 0
        operand = (statement.options.get("PROGRAM") or "").strip()
        where = f"{path}: {program_id}: EXEC CICS {command}"

        if not operand:
            unresolved.append(
                f"{where} at line {line} has no PROGRAM name, so its edge is missing"
            )
            return

        if "PROGRAM" in statement.literal_options:
            callee = _normalize_program_name(operand)
            node.calls.append(callee)
            call_edges.append(CallEdge(caller=program_id, callee=callee, kind=kind))
            return

        values: list[str] = []
        incomplete = True
        if tracker is not None:
            tracked, incomplete = tracker.resolve_variable(operand)
            values = sorted(callee_names(tracked))

        if not values:
            unresolved.append(
                f"{where} PROGRAM({operand}) at line {line}: no possible target "
                "could be resolved, so its edges are missing"
            )
            return

        if incomplete:
            unresolved.append(
                f"{where} PROGRAM({operand}) at line {line}: {len(values)} "
                "target(s) resolved but the value set is not exhaustive; "
                "further edges may exist"
            )
        for callee in values:
            node.calls.append(callee)
            call_edges.append(
                CallEdge(
                    caller=program_id,
                    callee=callee,
                    is_dynamic=True,
                    resolved=not incomplete,
                    kind=kind,
                )
            )

    # -- COPY edges -------------------------------------------------------

    def _read_source(self, path: str) -> str | None:
        try:
            return read_program_source(path, self.encoding)
        except (OSError, ValueError, PreprocessingError):
            return None

    def _collect_copy_edges(
        self,
        path: str,
        unit_ids: list[str],
        nodes: list[ProgramNode],
        copy_edges: list[CopyEdge],
        unresolved: list[str],
        errors: list[dict[str, Any]],
    ) -> None:
        """COPY edges for one program file, plus every nested member below it.

        The scan runs on the *raw* source: expansion resolves a COPY and then
        throws the edge away, and a file that failed to parse still has real
        COPY dependencies worth recording.
        """
        source = self._read_source(path)
        if source is None:
            error = {"path": path, "error": "could not be read for the COPY scan"}
            if error not in errors:
                errors.append(error)
            unresolved.append(f"{path}: COPY statements could not be scanned")
            return

        owner = unit_ids[0] if unit_ids else _program_id_from_path(path)
        if len(unit_ids) > 1:
            unresolved.append(
                f"{path}: holds {len(unit_ids)} program units "
                f"({', '.join(unit_ids)}); its COPY edges are attributed to the "
                f"outermost one ({owner})"
            )

        warnings: list[str] = []
        statements = extract_copy_statements(
            source, source_file=path, warnings=warnings, sql_include=True
        )
        for warning in warnings:
            unresolved.append(f"{path}: COPY statement not usable: {warning}")

        owner_nodes = [n for n in nodes if n.program_id == owner] or nodes
        for statement in statements:
            member = _normalize_member(statement.member_name)
            if not member:
                continue
            if statement.source_location is not None:
                self._copy_sites.setdefault(path, []).append(
                    (member, statement.source_location[1])
                )
            library = _normalize_library(statement.library_qualifier)
            member_path = self._resolve_member(
                member,
                library,
                path,
                unresolved,
                sql_include=statement.sql_include,
                written=statement.member_name,
                origin=path,
            )
            copy_edges.append(
                CopyEdge(
                    program=owner,
                    member=member,
                    path=member_path,
                    nested=False,
                    library=library,
                )
            )
            for node in owner_nodes:
                node.copies.append(member)
            self._walk_member(
                member,
                member_path,
                [(member, member_path)],
                copy_edges,
                unresolved,
                origin=path,
                owner=owner,
            )

    def _resolve_member(
        self,
        member: str,
        library: str | None,
        referrer: str,
        unresolved: list[str],
        *,
        sql_include: bool = False,
        written: str | None = None,
        origin: str | None = None,
    ) -> str | None:
        """Resolve *member* to a file, caching the answer (and the failure).

        *origin* is the program the COPY chain starts at: under
        ``LUCILLE_COPYBOOK_ORDER=nearest`` the expander ranks namesakes by
        nearness to it, so the graph resolves (and caches) per program then,
        and picks the member expansion picks.

        *written* is the member as the COPY statement spells it; it is what
        is resolved, exactly as the expander resolves it (#580) -- *member*,
        the upper-cased basename, is only the graph key. A lowercase file
        (`COPY ordrec.`) or a path literal (`COPY "sub/REC.cpy"`) is found
        through *written* and would be missed through *member*.

        A failure is reported for every reference that is not an INCLUDE of
        a precompiler-supplied member (:data:`_PRECOMPILER_MEMBERS`) or a
        COPY of a CICS-supplied one (:data:`_CICS_SUPPLIED_MEMBERS`), so a
        quiet ``INCLUDE SQLCA`` seen first cannot silence a later ``COPY
        SQLCA``. One note per (member, referrer): whichever of COPY / INCLUDE
        is seen first names it.
        """
        if self._resolver is None:
            return None
        target = written.strip() if written and written.strip() else member
        near = origin if _nearest_order() and origin else None
        key = (target, library, near)
        if key not in self._member_paths:
            try:
                self._member_paths[key] = self._resolver.resolve(
                    target, library, (near,) if near else ()
                )
            except Exception as exc:  # noqa: BLE001 -- an unresolvable member
                # is a finding, not a crash: record why and carry on.
                self._member_paths[key] = None
                self._member_failures[key] = f"{type(exc).__name__}: {exc}"
        resolved = self._member_paths[key]
        if (
            resolved is None
            and not (sql_include and member in _PRECOMPILER_MEMBERS)
            and not (not sql_include and member in _CICS_SUPPLIED_MEMBERS)
            and (member, referrer) not in self._reported_failures
        ):
            self._reported_failures.add((member, referrer))
            kind = "EXEC SQL INCLUDE" if sql_include else "COPY"
            named = f"{member} OF {library}" if library else member
            unresolved.append(
                f"{kind} member {named} (referenced by {referrer}) could not be "
                "resolved on the copybook search path: "
                f"{self._member_failures[key]}"
            )
        return resolved

    def _member_direct_copies(
        self, member: str, member_path: str | None, unresolved: list[str]
    ) -> list[tuple[str, str | None, bool, str]]:
        """What the file *member_path* itself COPYs or INCLUDEs.

        Keyed by file, not by member name: two libraries' members of one name
        are two files with their own nested COPY statements. Each entry is
        ``(member name, library, is EXEC SQL INCLUDE, member as written)``;
        empty when the member did not resolve.
        """
        if member_path is None:
            return []
        if member_path in self._member_copies:
            return self._member_copies[member_path]
        self._member_copies[member_path] = []
        source = self._read_source(member_path)
        if source is None:
            unresolved.append(
                f"copybook {member} ({member_path}) could not be read; its own "
                "nested COPY statements are unknown"
            )
            return []
        warnings: list[str] = []
        statements = extract_copy_statements(
            source, source_file=member_path, warnings=warnings, sql_include=True
        )
        for warning in warnings:
            unresolved.append(f"{member_path}: COPY statement not usable: {warning}")
        names = sorted(
            {
                (
                    _normalize_member(s.member_name),
                    _normalize_library(s.library_qualifier),
                    s.sql_include,
                    s.member_name,
                )
                for s in statements
                if _normalize_member(s.member_name)
            },
            key=lambda entry: (entry[0], entry[1] or "", entry[2], entry[3]),
        )
        self._member_copies[member_path] = names
        return names

    def _walk_member(
        self,
        member: str,
        member_path: str | None,
        stack: list[tuple[str, str | None]],
        copy_edges: list[CopyEdge],
        unresolved: list[str],
        origin: str | None = None,
        owner: str | None = None,
    ) -> None:
        """Emit nested member->member edges below *member*, cycle-safe;
        *origin*, the program file the chain starts at
        (:meth:`_resolve_member`), *owner* its id (a nested edge's ``origin``
        under nearest order).

        *stack* holds ``(member, file)`` pairs, so ``LIBA/REC`` copying
        ``LIBB/REC`` is a chain, not a cycle.
        """
        seen: set[tuple[str, str | None]] = set()
        for nested, library, sql_include, written in self._member_direct_copies(
            member, member_path, unresolved
        ):
            # The nested COPY's own library, as the expander resolves it.
            nested_path = self._resolve_member(
                nested,
                library,
                member,
                unresolved,
                sql_include=sql_include,
                written=written,
                origin=origin,
            )
            if (nested, library) in seen:
                # COPY and INCLUDE of one member: one edge, as for a program.
                continue
            seen.add((nested, library))
            copy_edges.append(
                CopyEdge(
                    program=member,
                    member=nested,
                    path=nested_path,
                    nested=True,
                    library=library,
                    parent_path=member_path,
                    origin=owner if _nearest_order() else None,
                )
            )
            if (nested, nested_path) in stack:
                unresolved.append(
                    "circular COPY chain: "
                    + " -> ".join([name for name, _ in stack] + [nested])
                )
                continue
            self._walk_member(
                nested,
                nested_path,
                [*stack, (nested, nested_path)],
                copy_edges,
                unresolved,
                origin=origin,
                owner=owner,
            )


#: Object-oriented member units: never a CALL target, so never a graph node.
_OO_MEMBER_KINDS = frozenset({"FACTORY", "OBJECT", "METHOD"})


def _node_statements(
    unit: CobolProgram,
) -> list[tuple[CobolProgram, CobolStatement]]:
    """``(owning unit, statement)`` for every statement of graph node *unit*:
    its own, plus, for a class, those of its FACTORY / OBJECT / METHOD
    units (#500)."""
    out = [(unit, statement) for statement in own_statements(unit)]
    for member in unit.contained_programs:
        if member.unit_kind in _OO_MEMBER_KINDS:
            out += _node_statements(member)
    return out


# ---------------------------------------------------------------------------
# Copybook change-impact analysis
# ---------------------------------------------------------------------------


@dataclass
class ImpactReport:
    """Everything a change to one copybook member would touch."""

    member: str
    direct_programs: list[str] = field(default_factory=list)
    transitive_programs: list[str] = field(default_factory=list)
    chains: list[list[str]] = field(default_factory=list)
    fields: list[str] = field(default_factory=list)
    unresolved: list[str] = field(default_factory=list)
    # Every file the member name resolved to. More than one when libraries
    # (COPY X OF LIB) hold different members of the same name.
    paths: list[str] = field(default_factory=list)

    @property
    def program_count(self) -> int:
        """Distinct programs affected, directly or transitively."""
        return len(set(self.direct_programs) | set(self.transitive_programs))

    def to_dict(self) -> dict[str, Any]:
        return {
            "member": self.member,
            "direct_programs": list(self.direct_programs),
            "transitive_programs": list(self.transitive_programs),
            "chains": [list(chain) for chain in self.chains],
            "fields": list(self.fields),
            "unresolved": list(self.unresolved),
            "caveats": list(self.unresolved),
            "paths": list(self.paths),
            "summary": {
                "direct_count": len(self.direct_programs),
                "transitive_count": len(self.transitive_programs),
                "program_count": self.program_count,
                "field_count": len(self.fields),
                "unresolved_count": len(self.unresolved),
            },
        }


class CopybookImpactAnalyzer:
    """Answers "can I safely change this copybook?" against a built graph.

    Reverses the COPY direction of a :class:`CodebaseGraph`: from a member,
    up through every nesting chain, to the programs a change would reach --
    plus the data items the member itself contributes, when its file resolved
    and could be parsed.
    """

    def __init__(self, graph: CodebaseGraph) -> None:
        self.graph = graph

    def analyze(self, member: str) -> ImpactReport:
        """Impact of changing *member* (bare name, file name or path)."""
        wanted = _normalize_member(member)
        unresolved: list[str] = []
        if not wanted:
            return ImpactReport(
                member=member,
                unresolved=[f"{member!r} is not a usable copybook member name"],
            )

        direct = self.graph.programs_using(wanted, transitive=False)
        everyone = self.graph.programs_using(wanted, transitive=True)
        transitive = sorted(set(everyone) - set(direct))

        chains = self._chains(wanted)
        if wanted not in self.graph.members:
            unresolved.append(
                f"no COPY statement in the graph references member {wanted}"
            )

        member_paths = self._member_paths(wanted)
        fields: set[str] = set()
        if not member_paths:
            unresolved.append(
                f"member {wanted} was not resolved to a file, so the data items "
                "it contributes are unknown"
            )
        else:
            if len(member_paths) > 1:
                unresolved.append(
                    f"member {wanted} resolves to {len(member_paths)} different "
                    f"files ({', '.join(member_paths)}); its fields are the union "
                    "of theirs"
                )
            for member_path in member_paths:
                path_fields, field_problem = _member_fields(member_path)
                fields.update(path_fields)
                if field_problem is not None:
                    unresolved.append(field_problem)

        return ImpactReport(
            member=wanted,
            direct_programs=direct,
            transitive_programs=transitive,
            chains=chains,
            fields=sorted(fields),
            unresolved=sorted(set(unresolved)),
            paths=member_paths,
        )

    def _member_paths(self, member: str) -> list[str]:
        return sorted(
            {e.path for e in self.graph.copy_edges if e.member == member and e.path}
        )

    def _chains(self, member: str) -> list[list[str]]:
        """One ``[program, outer, ..., member]`` chain per transitive reach.

        Walked edge by edge, so a chain only continues to the programs whose
        COPY resolved to the file the nested edge sits in (#351).
        """
        chains: list[list[str]] = []

        def walk(child: CopyEdge, tail: list[str]) -> None:
            for edge in self.graph.copy_edges:
                if not child._is_parent(edge):
                    continue
                if edge.nested:
                    if edge.program in tail:
                        # Circular COPY chain: already reported by the builder.
                        continue
                    walk(edge, [edge.program, *tail])
                else:
                    chains.append([edge.program, *tail])

        for edge in self.graph.copy_edges:
            if edge.member == member and edge.nested:
                walk(edge, [edge.program, member])
        unique = {tuple(chain) for chain in chains}
        return [list(chain) for chain in sorted(unique)]


def _member_fields(member_path: str) -> tuple[list[str], str | None]:
    """Data-item names a copybook file contributes, plus a reason on failure."""
    try:
        source = read_source(member_path)
    except (OSError, ValueError) as exc:
        return [], f"{member_path} could not be read: {exc}"

    # Imported lazily: the generators package pulls in the whole fixture
    # stack, which a call-graph build has no use for.

    # A ``:TAG:``-named item's real name only exists once a COPY ... REPLACING
    # fills the tag in, so it is reported as a gap rather than silently left
    # out (#356) -- whether or not the rest of the member parses.
    placeholders = _placeholder_names(source)
    placeholder_note = (
        f"{member_path}: data item(s) {', '.join(placeholders)} are named "
        "by REPLACING placeholders, so their names depend on each COPY "
        "... REPLACING and are not listed in fields"
        if placeholders
        else None
    )

    try:
        records = parse_copybook_records(source, filename=member_path)
    except Exception as exc:  # noqa: BLE001 -- a member that is not a record
        # layout (procedure-division text, say) is a reported gap, not a crash.
        if placeholder_note is not None:
            return [], placeholder_note
        return [], (
            f"{member_path}: data items could not be read ({type(exc).__name__}: {exc})"
        )

    names: set[str] = set()
    for record in records:
        for node in [record, *record.find_all_by_type("CobolDataItem")]:
            if isinstance(node, CobolDataItem) and node.name and not node.is_filler:
                names.add(node.name.upper())
    # A copybook holding only subordinate items gets a synthetic level-01 root
    # from parse_copybook_records ("LEVEL3-RECORD"). That name is this parser's
    # invention, not something the member contributes, so keep only names the
    # member's own text actually declares.
    declared = source.upper()
    # A placeholder-named item (``:Q:-AMT``, ``(9999-)AMT``) parses under its
    # template name, which no program uses; the note says why it is left out.
    fields = sorted(
        name for name in names if name in declared and name not in placeholders
    )
    return fields, placeholder_note


def _placeholder_names(source: str) -> list[str]:
    """``:TAG:``-placeholder data names a copybook declares, in source order."""
    found: list[str] = []
    for line in split_source_lines(source):
        if is_fixed_comment_line(line):
            continue
        for match in _PLACEHOLDER_DECLARATION.finditer(line):
            name = match.group(1).upper()
            if name not in found:
                found.append(name)
    return found
