"""Per-file fact derivation: one parse, every index's facts.

The workspace's root-wide indexes (programs, lineage, health,
statements, ``change_scope``) all take their facts from one parse of a
file. The derivation itself lives here, below the workspace, so
``lu scan``'s extraction workers compute the same facts from the parse
they already pay for and store them in the scan database, instead of
each consumer re-parsing and re-deriving.

Derivation reads a file only through :class:`ParseView`: the parse,
its memoized ``ProgramContext`` access, expanded-text line location,
display formatting and on-disk line reads. The workspace adapts its
:class:`~lucille.workspace.agent.workspace.ParsedProgram`; scan builds
:class:`CobolParseView` over its own parse. Caveats are data
(:data:`CaveatNote` triples), never a ``Response``.
"""

from __future__ import annotations

import contextlib
import functools
import json
import logging
import pickle
import re
import sys
import zlib
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from dataclasses import asdict, dataclass, field
from pathlib import Path
from typing import Any, Protocol

from .._source_text.columns import (
    code_area,
    has_plain_sequence_area,
    is_fixed_comment_line,
)
from ..batch import BatchResult
from ..models.ast_base import SourceLocation
from ..models.data_items import CobolDataItem
from ..models.program import CobolParagraph, CobolProgram, CobolSection
from ..models.sql_statements import (
    ExecSQLStatement,
    SQLStatementType,
)
from ..models.statements.base import CobolStatement
from ..models.statements.call import CallStatement, EntryStatement
from ..models.statements.io import IOOpenStatement
from ..models.statements.misc import SelectStatement
from ..models.walk import own_statements
from ..preprocess.copybook_expander import _looks_fixed_format as looks_fixed_format
from .codebase import (
    _normalize_program_name,
    graph_part_to_json,
    program_graph_ids,
)
from .context import ProgramContext
from .crud_matrix import CRUDMatrixGenerator
from .field_lineage import (
    FieldFlowAnalyzer,
    apply_source_map,
    normalize_ddname,
)
from .io_facts import cics_file_facts
from .language_env_analyzer import function_references
from .lineage_graph import add_written_names
from .lint import (
    stamp_body_origins,
    stamp_report_origins,
)
from .redundancy import RedundancyAnalyzer
from .technical_debt import TechnicalDebtAnalyzer
from .value_reach import start_names
from .value_tracker import DynamicCallAnalyzer
from .xref import (
    XrefAnalyzer,
    _contained_node_ids,
)

log = logging.getLogger(__name__)
logger = logging.getLogger(__name__)

#: Bumped whenever :class:`DerivedFacts` or anything it holds changes
#: shape: facts stored from another version are never read. The single
#: shape stamp for both the workspace facts cache and the scan database.
FACTS_VERSION = "16"

#: (kind, message, effect) of one caveat about a file's facts.
CaveatNote = tuple[str, str, str | None]
Note = Callable[[str, str, str | None], None]


@contextmanager
def _quiet() -> Iterator[None]:
    """Route stray ``print()`` output to stderr while a report is built."""
    with contextlib.redirect_stdout(sys.stderr):
        yield


def _collector(bucket: list[CaveatNote]) -> Note:
    def note(kind: str, message: str, effect: str | None) -> None:
        bucket.append((kind, message, effect))

    return note


def _flow(view: ParseView, unit: Any) -> Any:
    return view.flow(unit)


class ParseView(Protocol):
    """What fact derivation reads of one parsed file."""

    @property
    def ast(self) -> Any: ...
    @property
    def result(self) -> Any: ...
    @property
    def source_map(self) -> dict[int, tuple[str, int]] | None: ...
    @property
    def caveats(self) -> list[CaveatNote]: ...
    @property
    def is_copybook(self) -> bool: ...

    def context(self, unit: Any) -> Any: ...
    def flow(self, unit: Any) -> Any: ...
    def xref(self, unit: Any) -> Any: ...
    def report(self, name: str, unit: Any, build: Callable[[], Any]) -> Any: ...
    def display(self, path: str) -> str: ...
    def locate(
        self,
        line: int | None,
        column: int | None = None,
        *,
        note: Note | None = None,
        column_known: bool = True,
    ) -> dict[str, Any] | None: ...
    def read_lines(self, file: str) -> list[str]: ...


class CobolParseView:
    """A :class:`ParseView` over a plain cobol parse (scan's extraction)."""

    def __init__(
        self,
        path: str,
        result: Any,
        source_map: dict[int, tuple[str, int]] | None,
        *,
        display: Callable[[str], str] = str,
        read_lines: Callable[[str], list[str]] | None = None,
        caveats: list[CaveatNote] | None = None,
        is_copybook: bool = False,
        root: Any = None,
    ) -> None:
        self._path = path
        self._result = result
        self._source_map = source_map
        self._display = display
        self._read_lines = read_lines or _empty_lines
        self._caveats = caveats or []
        self._is_copybook = is_copybook
        # The parse's shared root ProgramContext, when the caller already
        # built one for the parse: context() then hands out the same
        # per-unit contexts that caller used, so the facts reuse the
        # cross-reference, flow graph, value tracker and dead-code report
        # instead of rebuilding them. None builds fresh contexts here.
        self._root = root
        self._reports: dict[tuple[str, int], Any] = {}
        self._contexts: dict[int, Any] = {}

    @property
    def ast(self) -> Any:
        return self._result.ast

    @property
    def result(self) -> Any:
        return self._result

    @property
    def source_map(self) -> dict[int, tuple[str, int]] | None:
        return self._source_map

    @property
    def caveats(self) -> list[CaveatNote]:
        return self._caveats

    @property
    def is_copybook(self) -> bool:
        return self._is_copybook

    def context(self, unit: Any) -> Any:
        if self._root is not None:
            return self._root.unit(unit)
        found = self._contexts.get(id(unit))
        if found is None or found.ast is not unit:
            found = self._contexts[id(unit)] = ProgramContext(unit)
        return found

    def flow(self, unit: Any) -> Any:
        return self.context(unit).flow

    def xref(self, unit: Any) -> Any:
        with _quiet():
            return self.context(unit).xref

    def report(self, name: str, unit: Any, build: Callable[[], Any]) -> Any:
        key = (name, id(unit))
        if key not in self._reports:
            with _quiet():
                self._reports[key] = build()
        return self._reports[key]

    def display(self, path: str) -> str:
        return self._display(path)

    def locate(
        self,
        line: int | None,
        column: int | None = None,
        *,
        note: Note | None = None,
        column_known: bool = True,
    ) -> dict[str, Any] | None:
        if line is None or line <= 0:
            return None
        if self._source_map is None:
            origin: tuple[str, int] | None = (self._path, line)
        else:
            origin = self._source_map.get(line)
        if origin is None:
            if note is not None:
                note(
                    "unmapped-location",
                    "some locations could not be traced back to a file on disk "
                    "and are reported as null",
                    None,
                )
            return None
        file, file_line = origin
        return {"file": self._display(file), "line": file_line}

    def read_lines(self, file: str) -> list[str]:
        return self._read_lines(file)


def _empty_lines(file: str) -> list[str]:
    return []


class LineReader:
    """On-disk lines of the files one derivation cites, each read once,
    with statement text as rows show it."""

    def __init__(self, view: ParseView) -> None:
        self.view = view
        self._held: dict[str, list[str]] = {}
        self._fixed: dict[str, bool] = {}

    def of(self, file: str) -> list[str]:
        if file not in self._held:
            self._held[file] = self.view.read_lines(file)
        return self._held[file]

    def line(self, file: str, number: int) -> str:
        lines = self.of(file)
        return lines[number - 1] if 0 < number <= len(lines) else ""

    def fixed(self, file: str) -> bool:
        if file not in self._fixed:
            self._fixed[file] = looks_fixed_format("\n".join(self.of(file)))
        return self._fixed[file]

    def text(self, file: str, number: int) -> str:
        return _statement_text(self.line(file, number), fixed=self.fixed(file))


_DATA_SECTIONS: tuple[str, ...] = (
    "FILE",
    "WORKING-STORAGE",
    "LOCAL-STORAGE",
    "LINKAGE",
)

_DECLARED_KINDS = frozenset({"data-item", "condition-name"})

MAX_TEXT = 160

_SQL_WRITE_ROLES = {
    "INSERT": "insert",
    "UPDATE": "update",
    "DELETE": "delete",
    "TRUNCATE": "delete",
    "MERGE": "merge",
}

_DLI_INTERFACES = frozenset({"CBLTDLI", "AIBTDLI", "CEETDLI", "AERTDLI"})

_STATEMENT_SPAN = 200

_LITERAL_OR_COMMENT = re.compile(r"'(?:[^']|'')*'|\"(?:[^\"]|\"\")*\"|\*>.*$")

_Open = tuple[str, str, str, int | None]


@dataclass
class UnitFacts:
    """One program unit, as the ``programs`` index keeps it."""

    program_id: str
    file: str
    #: 0 for an outermost (or stacked) unit of its file, 1 for one nested in
    #: it, ...
    depth: int
    #: ``PROGRAM``, or ``CLASS`` / ``FACTORY`` / ``OBJECT`` / ``METHOD``.
    unit_kind: str = "PROGRAM"
    #: Its id in the codebase graph: the PROGRAM-ID, qualified by the
    #: programs it is nested in for a nested one (``OUTER/INNER``, #532).
    graph_id: str = ""
    #: Its alternate ``ENTRY 'name'`` names, uppercased: a ``CALL 'name'``
    #: reaches this program too (#521).
    entries: list[str] = field(default_factory=list)
    #: ``program_brief``'s ``calls`` rows: target, via, dynamic, candidates
    #: and the sites (on-disk locations) of every CALL / LINK / XCTL.
    calls: list[dict[str, Any]] = field(default_factory=list)
    #: ``COBOL``, or ``PL/I`` / ``assembler`` for a source read through a
    #: sibling parser (:mod:`.languages`).
    language: str = "COBOL"
    #: The services it requests itself (``CICS``, ``DB2 SQL``, ``IMS``,
    #: ``MQ``), and whether its LINKAGE SECTION declares DFHCOMMAREA:
    #: what ``RunsAs`` reads.
    services: list[str] = field(default_factory=list)
    commarea: bool = False
    #: Every EXEC CICS file-control command (``cics_file_uses()``): the CICS
    #: file it names, the access it makes and where, for ``dataset_users``.
    cics_files: list[dict[str, Any]] = field(default_factory=list)

    @property
    def is_call_target(self) -> bool:
        """False for a FACTORY / OBJECT / METHOD-ID unit: no ``CALL`` can
        reach one, and the codebase graph has no node for it -- what it
        CALLs is counted on its class (#500)."""
        return self.unit_kind not in ("FACTORY", "OBJECT", "METHOD")


@dataclass
class StatementRow:
    """One PROCEDURE DIVISION statement, as find_statements searches it."""

    program: str
    file: str
    line: int
    verb: str
    paragraph: str | None
    section: str | None
    text: str
    #: Operand name (bare and qualified, uppercased) -> roles in it.
    operands: dict[str, list[str]] = field(default_factory=dict)

    def to_dict(self, matched: list[str] | None = None) -> dict[str, Any]:
        row: dict[str, Any] = {
            "location": {"file": self.file, "line": self.line},
            "program": self.program,
            "verb": self.verb,
            "paragraph": self.paragraph,
            "text": self.text,
        }
        if self.section:
            row["section"] = self.section
        if matched:
            row["operand_roles"] = matched
        return row


@dataclass
class ScopeRow:
    """One declared data item or condition name of a program unit, with
    everything ``change_scope`` reports about it."""

    #: The name, upper-cased, and it with the names a ``COPY ... REPLACING``
    #: member spells it with.
    name: str
    names: frozenset[str]
    #: The enclosing items, innermost first, and each one's spellings.
    ancestors: tuple[str, ...]
    ancestor_names: tuple[frozenset[str], ...]
    #: The file declaring it, or None when the line could not be placed.
    where: str | None
    notes: tuple[str, ...]
    #: Disk file -> the lines of the statements that refer to it.
    references: tuple[tuple[str, tuple[int, ...]], ...]
    #: What placing the declaration, then the references, could not vouch for.
    caveats: tuple[CaveatNote, ...] = ()
    reference_caveats: tuple[CaveatNote, ...] = ()


@dataclass
class LineageFacts:
    """One unit's field-flow report, as the ``lineage`` index joins it."""

    program: str
    report: dict[str, Any]
    #: ((PROGRAM-ID, line, edge kind, statement), file) of every edge.
    edge_files: list[tuple[tuple[str, int, str, str], str]] = field(
        default_factory=list
    )
    #: The names ``value_reach`` can find a start under in the unit
    #: (``lucille.cobol.api.start_names``), sorted; None when they could
    #: not be read: the unit is then parsed to see.
    start_names: list[str] | None = None


@dataclass
class ScopeFacts:
    """What ``change_scope`` must know of a file to leave it unparsed when
    it cannot declare the field asked about."""

    #: The file is a copybook kept among the programs: never searched.
    is_copybook: bool = False
    #: Each program unit's PROGRAM-ID ("" when it has none), in order.
    units: list[str] = field(default_factory=list)
    #: Every data item and condition name the file's units declare,
    #: upper-cased, each also under the names a ``COPY ... REPLACING``
    #: member spells it with.
    declared: frozenset[str] = frozenset()
    #: (detail, effect) of each COPY the parse could not expand, in order.
    unresolved: list[tuple[str, str | None]] = field(default_factory=list)


def _units_with_depth(
    program: CobolProgram, depth: int = 0
) -> Iterator[tuple[CobolProgram, int]]:
    yield program, depth
    for contained in program.contained_programs:
        # The source nesting: a stacked unit is outermost, not contained
        # (#532).
        yield from _units_with_depth(contained, contained.nesting_depth)


def _entry_names(unit: CobolProgram) -> list[str]:
    """*unit*'s own ``ENTRY 'name'`` names, normalized like PROGRAM-IDs."""

    return sorted(
        {
            _normalize_program_name(statement.entry_name)
            for statement in own_statements(unit)
            if isinstance(statement, EntryStatement) and statement.entry_name
        }
        - {""}
    )


def unit_services(unit: Any) -> list[str]:
    """The services a COBOL unit requests itself: ``CICS``, ``DB2 SQL``,
    ``IMS`` (EXEC DLI or a CALL to a DL/I interface), the vocabulary of a
    PL/I or assembler source's ``services``."""

    found: set[str] = set()
    for statement in own_statements(unit):
        kind = type(statement).__name__
        if kind == "ExecCicsStatement":
            found.add("CICS")
        elif kind == "ExecSQLStatement":
            found.add("DB2 SQL")
        elif kind == "ExecImsStatement":
            found.add("IMS")
        elif kind == "CallStatement":
            target = str(getattr(statement, "called_program", "") or "").upper()
            if target.strip("'\"") in _DLI_INTERFACES:
                found.add("IMS")
    return sorted(found)


def cics_file_uses(view: Any, unit: Any, note: Note) -> list[dict[str, Any]]:
    """One row per EXEC CICS file-control command of *unit* (READ, WRITE,
    REWRITE, DELETE, browse): ``files`` (the CICS file names it can reach),
    ``complete`` (False when ``FILE(data-item)`` takes a value the tracker
    could not resolve), ``via`` (that data item), ``command``, ``access``
    (read / create / update / delete), ``location`` and ``paragraph``.

    ``FILE(LIT-ACCTFILENAME)`` with ``VALUE 'ACCTDAT '`` names ACCTDAT: the
    data item is resolved as a ``CALL`` variable is (``DynamicCallAnalyzer``),
    trailing blanks dropped.
    """

    rows: list[dict[str, Any]] = []
    tracker: DynamicCallAnalyzer | None = None
    for fact in cics_file_facts(own_statements(unit)):
        if fact.access is None or not fact.value:
            continue
        statement = fact.node
        row: dict[str, Any] = {"command": fact.command, "access": fact.access}
        if fact.literal:
            row["files"] = [fact.file]
            row["complete"] = True
        else:
            if tracker is None:
                tracker = view.context(unit).dynamic_calls
            values, incomplete = tracker.resolve_variable(fact.value)
            files = list(dict.fromkeys(v.rstrip().upper() for v in values if v.strip()))
            row["files"] = files
            row["complete"] = bool(files) and not incomplete
            row["via"] = fact.value
        line = statement.location.line if statement.location else None
        row["location"] = view.locate(line, note=note)
        paragraph, _section = _procedure_of(statement)
        if paragraph:
            row["paragraph"] = paragraph
        rows.append(row)
    return rows


@dataclass
class _FoundItem:
    """A data item, the 01/77 record it lies in, and its section."""

    item: CobolDataItem
    root: CobolDataItem
    section: str
    #: Names from the record down to the item, as layouts name them.
    path: tuple[str, ...]


def _walk_data_items(unit: CobolProgram) -> Iterator[_FoundItem]:
    data = unit.get_division("DATA")
    if data is None:
        return
    for name in _DATA_SECTIONS:
        section = data.get_section_by_name(name)
        if not isinstance(section, CobolSection):
            continue
        for root in section.data_items:
            stack: list[tuple[CobolDataItem, tuple[str, ...]]] = [(root, (root.name,))]
            while stack:
                item, path = stack.pop()
                yield _FoundItem(item, root, name, path)
                children = [
                    c
                    for c in item.children
                    if isinstance(c, CobolDataItem) and c.level != 77
                ]
                for child in reversed(children):
                    stack.append((child, (*path, child.layout_name)))


def unit_commarea(unit: Any) -> bool:
    """Whether the unit's LINKAGE SECTION declares DFHCOMMAREA: a program
    CICS LINKs or XCTLs to, whether or not it issues EXEC CICS itself."""

    return any(
        found.section == "LINKAGE" and found.item.name.upper() == "DFHCOMMAREA"
        for found in _walk_data_items(unit)
    )


def _field_flow(unit: CobolProgram | ProgramContext) -> Any:
    """The unit's field lineage report; given the parse's shared
    ``ProgramContext`` of the unit, its cross-reference, value tracker run
    and layout index are reused (``ParseView.context``)."""

    return FieldFlowAnalyzer().analyze(unit)


def _redundancy(ctx: Any) -> Any:
    """The unit's redundancy report, on the view's context of the unit so
    its dead-code and unused-variable runs are the ones already built."""

    return RedundancyAnalyzer().analyze(ctx)


def _debt(view: ParseView, unit: CobolProgram, redundancy: Any) -> Any:
    """The health score, sharing the flow graph and redundancy report the
    other tools already computed (the same key as ``program_brief``'s)."""

    view.flow(unit)  # built under _quiet, then shared
    return TechnicalDebtAnalyzer().analyze(
        view.context(unit), redundancy_report=redundancy
    )


def _crud(view: ParseView, unit: CobolProgram) -> Any:

    return view.report("crud", unit, lambda: CRUDMatrixGenerator().analyze(unit))


def _file_facts(view: ParseView, unit: CobolProgram) -> dict[str, Any]:
    """Every FD/SD's facts (organization, keys, records), by upper-cased name."""

    def build() -> dict[str, Any]:
        # Only file_names()/file_facts() are read below, so the file-only
        # index suffices (no flatten_record pass).
        index = view.context(unit).file_layout
        facts: dict[str, Any] = {}
        for name in index.file_names():
            fact = index.file_facts(name)
            if fact is not None:
                facts[name.upper()] = fact
        return facts

    result: dict[str, Any] = view.report("file-facts", unit, build)
    return result


def _selects(view: ParseView, unit: CobolProgram, note: Note) -> list[dict[str, Any]]:

    facts = _file_facts(view, unit)
    inner = _contained_node_ids(unit)
    rows: list[dict[str, Any]] = []
    for node in unit.traverse_depth_first():
        if id(node) in inner or not isinstance(node, SelectStatement):
            continue
        if not node.file_name:
            continue
        row: dict[str, Any] = {"file_name": node.file_name}
        if node.assign_using:
            # The DD is a data item's value at run time.
            row["ddname"] = None
            row["assign_using"] = node.assign_using
        else:
            row["ddname"] = (
                normalize_ddname(node.assign_external_name or node.assign_to) or None
            )
        if node.is_optional:
            row["optional"] = True
        fact = facts.get(node.file_name.upper())
        if fact is not None and fact.record_type == "SD":
            row["sort_work_file"] = True
        row["declared_at"] = view.locate(
            node.location.line if node.location else None,
            note=note,
            column_known=False,
        )
        rows.append(row)
    return rows


def _open_lines(view: ParseView, unit: Any) -> dict[tuple[str, str], tuple[str, int]]:
    """(file, OPEN mode) -> where on disk its first OPEN in *unit* is."""

    lines: dict[tuple[str, str], tuple[str, int]] = {}
    for stmt in unit.find_all_by_type("IOOpenStatement"):
        if not isinstance(stmt, IOOpenStatement) or stmt.location is None:
            continue
        file_modes = getattr(stmt, "file_modes", None) or {}
        for file_name in stmt.file_names:
            mode = (file_modes.get(file_name) or stmt.open_mode or "").upper()
            if not mode or (file_name.upper(), mode) in lines:
                continue
            at = view.locate(stmt.location.line)
            if at is not None:
                lines[(file_name.upper(), mode)] = (at["file"], at["line"])
    return lines


def _dd_uses(
    view: ParseView,
    unit: Any,
    selects: list[dict[str, Any]],
    crud: Any,
    file: str,
) -> tuple[dict[str, set[str]], dict[str, list[_Open]]]:
    """DD name -> the modes *unit* opens it in, and DD name -> each OPEN,
    from its SELECT rows and its CRUD report; *file* stands for an OPEN
    whose line is not known."""
    modes = {
        e.file_name.upper(): {str(m).upper() for m in e.open_modes}
        for e in crud.file_entries
    }
    lines = _open_lines(view, unit)
    by_dd: dict[str, set[str]] = {}
    opens: dict[str, list[_Open]] = {}
    for row in selects:
        if row.get("ddname"):
            ddname = row["ddname"].upper()
            file_name = row["file_name"].upper()
            by_dd.setdefault(ddname, set()).update(modes.get(file_name, set()))
            for mode in sorted(modes.get(file_name, set())):
                opens.setdefault(ddname, []).append(
                    (mode, file_name, *lines.get((file_name, mode), (file, None)))
                )
    return by_dd, opens


def file_uses(view: ParseView, file: str, note: Note) -> list[dict[str, Any]]:
    """What :class:`_ProgramUses` reads of each program unit of *parsed*
    (outermost first), as JSON values: ``program`` (upper-cased), ``by_dd``
    (DD -> sorted open modes; None when the SELECTs could not be read) and
    ``opens`` (DD -> [mode, file name, source file, line]). Raises when the
    file use of a unit cannot be analyzed: such a file is not kept, so the
    question parses it and reports why."""

    units: list[dict[str, Any]] = []
    for unit in view.ast.program_units():
        row: dict[str, Any] = {
            "program": (unit.program_name or "").upper(),
            "by_dd": None,
            "opens": {},
        }
        units.append(row)
        try:
            with _quiet():
                selects = _selects(view, unit, note)
        except Exception:  # noqa: BLE001 -- as _program_selects: no SELECT join
            logger.debug("SELECT files of %s not read", file, exc_info=True)
            continue
        with _quiet():
            crud = _crud(view, unit)
        by_dd, opens = _dd_uses(view, unit, selects, crud, file)
        row["by_dd"] = {dd: sorted(modes) for dd, modes in by_dd.items()}
        row["opens"] = {dd: [list(one) for one in rows] for dd, rows in opens.items()}
    return units


def _call_targets(values: list[str]) -> list[str]:
    """Traced CALL / LINK / XCTL targets as the program names they reach:
    trailing blanks dropped (``MOVE 'SUBY    ' TO WS-P`` of a PIC X(8)
    calls SUBY, #754), duplicates after that merged."""
    return list(dict.fromkeys(v.rstrip() for v in values))


def _site_candidates(row: dict[str, Any]) -> None:
    """Narrow a dynamic row to what its sites reach.

    The tracker gives each site the value the MOVE just before it leaves,
    when there is one (``MOVE 'PGMB' TO WS-PGM`` then ``XCTL PROGRAM(WS-PGM)``
    in one WHEN branch), else every value the variable takes in the unit.
    The row's ``candidates`` become the union over its sites, and a site
    whose own differ carries ``candidates`` / ``candidates_complete``, so
    ``callers_of`` lists that site only under the program it reaches.
    """
    per_site: list[tuple[dict[str, Any], list[str], bool]] = []
    for site in row["sites"]:
        node = site.pop("_node", None)
        if node is None:
            _drop_nodes(row)
            return
        narrowed = node.get_metadata("site_values")
        if narrowed is not None:
            raw = list(narrowed)
            incomplete = node.get_metadata("site_values_incomplete")
        else:
            raw = (
                node.possible_values
                if isinstance(node, CallStatement)
                else list(node.get_metadata("possible_values") or [])
            )
            incomplete = node.get_metadata("possible_values_incomplete")
        values = _call_targets(raw)
        complete = bool(values) and not incomplete
        per_site.append((site, values, complete))
    union = list(dict.fromkeys(v for _, values, _ in per_site for v in values))
    complete = bool(per_site) and all(c for _, _, c in per_site)
    nested = set(row.get("nested_candidates") or [])
    row["candidates"] = union
    row["candidates_complete"] = complete
    if nested:
        row["nested_candidates"] = [v for v in union if v in nested]
        if not row["nested_candidates"]:
            del row["nested_candidates"]
    for site, values, site_complete in per_site:
        if set(values) != set(union) or site_complete != complete:
            site["candidates"] = values
            site["candidates_complete"] = site_complete


def _drop_nodes(row: dict[str, Any]) -> None:
    """A site with no statement node: the row keeps its unit-wide values."""
    for site in row["sites"]:
        site.pop("_node", None)


def _collect_external_calls(
    view: ParseView,
    unit: CobolProgram,
    flow: Any,
    rows: dict[tuple[str, str], dict[str, Any]],
    resolve_dynamic: Any,
    note: Note,
) -> None:
    # The dynamic CALL statements by line: each site's own candidates are
    # read off its node once the tracker has run.
    dynamic_calls = {
        statement.location.line: statement
        for statement in own_statements(unit)
        if isinstance(statement, CallStatement)
        and statement.is_dynamic
        and statement.location is not None
    }
    for call in flow.external_calls:
        target = str(call.get("program") or "")
        dynamic = bool(call.get("is_dynamic"))
        row = rows.get((target.upper(), "CALL"))
        if row is None:
            row = {"program": target, "via": "CALL", "dynamic": dynamic, "sites": []}
            if dynamic:
                values, complete = resolve_dynamic(target)
                row["candidates"] = values
                row["candidates_complete"] = complete
                nested = [v for v in values if unit.nested_program_called(v)]
                if nested:
                    row["nested_candidates"] = nested
            elif unit.nested_program_called(target) is not None:
                # COBOL scope: the CALL reaches the program nested here,
                # not a separately compiled one of that name (#532).
                row["nested"] = True
            rows[(target.upper(), "CALL")] = row
        location = call.get("location")
        line = location.get("line") if isinstance(location, dict) else None
        site: dict[str, Any] = {
            "paragraph": call.get("called_from"),
            "location": view.locate(line, note=note),
        }
        if dynamic and line in dynamic_calls:
            site["_node"] = dynamic_calls[line]
        row["sites"].append(site)


def _collect_cics_calls(
    view: ParseView,
    unit: CobolProgram,
    rows: dict[tuple[str, str], dict[str, Any]],
    resolve_dynamic: Any,
    note: Note,
) -> None:
    for statement in own_statements(unit):
        if getattr(statement, "node_type", None) != "EXEC_CICS":
            continue
        cics: Any = statement
        command = (cics.cics_command or "").upper()
        linked = (cics.options or {}).get("PROGRAM")
        if command not in ("LINK", "XCTL") or not linked:
            continue
        literal = "PROGRAM" in cics.literal_options
        row = rows.get((linked.upper(), command))
        if row is None:
            row = {
                "program": linked,
                "via": f"EXEC CICS {command}",
                "dynamic": not literal,
                "sites": [],
            }
            if not literal:
                values, complete = resolve_dynamic(linked)
                row["candidates"] = values
                row["candidates_complete"] = complete
            rows[(linked.upper(), command)] = row
        site: dict[str, Any] = {"location": view.locate(cics.location.line, note=note)}
        if not literal:
            site["_node"] = cics
        row["sites"].append(site)


def _collect_user_function_calls(
    view: ParseView,
    unit: CobolProgram,
    rows: dict[tuple[str, str], dict[str, Any]],
    note: Note,
) -> None:
    declared = frozenset(unit.user_function_names())
    if not declared:
        return
    # FUNCTION name(...) of a user-defined function the REPOSITORY
    # paragraph declares: control passes to that FUNCTION-ID unit.

    for statement in own_statements(unit):
        for name in function_references(statement, declared):
            if name not in declared:
                continue
            row = rows.get((name, "FUNCTION"))
            if row is None:
                row = rows[(name, "FUNCTION")] = {
                    "program": name,
                    "via": "FUNCTION",
                    "dynamic": False,
                    "sites": [],
                }
            line = statement.location.line if statement.location else None
            row["sites"].append({"location": view.locate(line, note=note)})


def _calls(
    view: ParseView, unit: CobolProgram, flow: Any, note: Note
) -> list[dict[str, Any]]:
    """Every program *unit* CALLs (or LINKs/XCTLs to), one row per target."""

    rows: dict[tuple[str, str], dict[str, Any]] = {}
    tracker: DynamicCallAnalyzer | None = None

    def resolve_dynamic(target: str) -> tuple[list[str], bool]:
        nonlocal tracker
        if tracker is None:
            tracker = view.context(unit).dynamic_calls
        values, incomplete = tracker.resolve_variable(target)
        values = _call_targets(values)
        return values, bool(values) and not incomplete

    _collect_external_calls(view, unit, flow, rows, resolve_dynamic, note)
    _collect_cics_calls(view, unit, rows, resolve_dynamic, note)
    for row in rows.values():
        if row.get("dynamic"):
            _site_candidates(row)
    _collect_user_function_calls(view, unit, rows, note)
    return list(rows.values())


def _procedure_of(statement: Any) -> tuple[str | None, str | None]:
    """(paragraph, section) *statement* is written in."""
    paragraph = section = None
    node = getattr(statement, "parent", None)
    while node is not None:
        if isinstance(node, CobolParagraph) and paragraph is None:
            paragraph = node.paragraph_name
        if isinstance(node, CobolSection):
            section = node.section_name
            break
        if isinstance(node, CobolProgram):
            break
        node = getattr(node, "parent", None)
    return paragraph, section


def _statement_text(text: str, *, fixed: bool | None = None) -> str:
    """A source line as a row shows it: sequence and indicator areas off
    (in a fixed-format file -- *fixed*; when None, when the line itself
    looks fixed-format), blanks collapsed, at most :data:`MAX_TEXT`
    characters."""
    if fixed is None:
        fixed = has_plain_sequence_area(text)
    if len(text) > 7 and fixed:
        text = code_area(text)
    text = " ".join(text.split())
    return text if len(text) <= MAX_TEXT else text[: MAX_TEXT - 1] + "…"


def _replaced_name_map(view: ParseView) -> dict[str, set[str]]:
    # A COPY ... REPLACING member's field answers to the name the member
    # spells it with too (``:P:-AMT`` for ``CURR-AMT``).
    written_as: dict[str, set[str]] = {}
    replaced = getattr(view.result, "expansion_replaced_names", None) or {}
    for word, words in replaced.items():
        for new in words:
            written_as.setdefault(new, set()).add(word)
    return written_as


def _unit_operands(
    report: Any, written_as: dict[str, set[str]]
) -> dict[tuple[int, str], dict[str, set[str]]]:
    operands: dict[tuple[int, str], dict[str, set[str]]] = {}
    for entry in report.entries:
        if entry.kind not in ("data-item", "condition-name", "file", "index"):
            continue
        names = {entry.name.upper(), *written_as.get(entry.name.upper(), ())}
        if entry.qualified_name:
            names.add(entry.qualified_name.upper())
        for ref in entry.references:
            key = (ref.location.line, ref.statement)
            held = operands.setdefault(key, {})
            for n in names:
                held.setdefault(n, set()).add(ref.role)
    return operands


def _enrich_sql_operands(
    statement: Any,
    cursors: dict[str, list[str]],
    ops: dict[str, set[str]],
    text: str,
) -> tuple[dict[str, set[str]], str]:
    tables = _sql_table_roles(statement, cursors)
    if not tables:
        return ops, text
    ops = {k: set(v) for k, v in ops.items()}
    for table, role in tables.items():
        for qualified in {table, table.rsplit(".", 1)[-1]}:
            ops.setdefault(qualified, set()).add(role)
    if text.upper() == "EXEC SQL":
        # The statement itself is on the lines that follow.
        text = _statement_text("EXEC SQL " + str(getattr(statement, "sql_text", "")))
    return ops, text


def _cursor_tables(unit: CobolProgram) -> dict[str, list[str]]:
    """Cursor name -> the tables its DECLARE CURSOR selects from, wherever
    in *unit* the DECLARE is coded (often WORKING-STORAGE)."""

    cursors: dict[str, list[str]] = {}
    for node in unit.traverse_depth_first():
        if (
            isinstance(node, ExecSQLStatement)
            and node.sql_type == SQLStatementType.DECLARE_CURSOR
            and node.cursor_name
        ):
            held = cursors.setdefault(node.cursor_name.upper(), [])
            held += [t.upper() for t in node.tables if t and t.upper() not in held]
    return cursors


def _sql_table_roles(statement: Any, cursors: dict[str, list[str]]) -> dict[str, str]:
    """The SQL tables an EXEC SQL statement names, each with its role: the
    one a data change targets ``insert`` / ``update`` / ``delete`` /
    ``merge``, any other ``read``; an OPEN or FETCH reads its cursor's."""

    if not isinstance(statement, ExecSQLStatement):
        return {}
    kind = statement.sql_type
    tables = [t.upper() for t in statement.tables if t]
    roles: dict[str, str] = {}
    for verb, table in getattr(statement, "data_change_tables", []):
        roles[table.upper()] = _SQL_WRITE_ROLES.get(verb, "merge")
    if kind in _SQL_WRITE_ROLES and tables:
        roles.setdefault(tables[0], _SQL_WRITE_ROLES[kind])
        tables = tables[1:]
    elif kind in (SQLStatementType.OPEN_CURSOR, SQLStatementType.FETCH):
        tables = list(cursors.get((statement.cursor_name or "").upper(), []))
    for table in tables:
        roles.setdefault(table, "read")
    return roles


def statement_verb(statement: Any) -> str:
    """What a reader calls *statement*: ``MOVE``, ``EXEC CICS LINK``,
    ``EXEC SQL SELECT``, ``EXEC DLI GU``."""
    cics = getattr(statement, "_cics_command", None)
    if cics:
        return f"EXEC CICS {str(cics).upper()}"
    ims = getattr(statement, "_ims_command", None)
    if ims:
        return f"EXEC DLI {str(ims).upper()}"
    kind = str(getattr(statement, "statement_type", "") or type(statement).__name__)
    if type(statement).__module__.endswith("sql_statements"):
        sql = getattr(statement, "sql_type", None) or kind
        return f"EXEC SQL {str(sql).upper()}".replace("EXEC SQL EXEC-SQL", "EXEC SQL")
    return kind.upper()


def statement_rows(
    view: ParseView, lines: LineReader, note: Note
) -> Iterator[StatementRow]:
    """Every statement of every unit of *view*, with its operands."""

    written_as = _replaced_name_map(view)
    for unit in view.ast.program_units():
        name = unit.program_name or "<unnamed>"
        operands = _unit_operands(view.xref(unit), written_as)
        cursors = _cursor_tables(unit)
        for statement in own_statements(unit):
            location = getattr(statement, "location", None)
            if location is None or not location.line:
                continue
            located = view.locate(location.line, note=note)
            if located is None:
                continue
            paragraph, section = _procedure_of(statement)
            ops = operands.get((location.line, type(statement).__name__), {})
            text = lines.text(located["file"], located["line"])
            ops, text = _enrich_sql_operands(statement, cursors, ops, text)
            yield StatementRow(
                program=name,
                file=located["file"],
                line=located["line"],
                verb=statement_verb(statement),
                paragraph=paragraph,
                section=section,
                text=text,
                operands={k: sorted(v) for k, v in ops.items()},
            )


def _items_by_place(unit: Any) -> dict[tuple[str, int | None], Any]:
    """(name, expanded-text line) -> the first data item declared there."""

    found: dict[tuple[str, int | None], Any] = {}
    for node in unit.traverse_depth_first():
        if isinstance(node, CobolDataItem):
            key = (node.name.upper(), getattr(node.location, "line", None))
            found.setdefault(key, node)
    return found


def _unit_rows(
    view: ParseView,
    unit: Any,
    written_as: dict[str, set[str]],
    disk_lines: Any,
) -> list[ScopeRow]:
    def spellings(word: str) -> frozenset[str]:
        upper = word.upper()
        return frozenset({upper, *written_as.get(upper, ())})

    items: dict[tuple[str, int | None], Any] | None = None
    starts: dict[str, set[int]] | None = None
    rows: list[ScopeRow] = []
    for entry in view.xref(unit).entries:
        # The cross-reference lists a name nothing declares (an unexpanded
        # COPY, a typo) so its references are kept; it is no declaration.
        if entry.kind not in _DECLARED_KINDS or entry.definition is None:
            continue
        definition = entry.definition
        placing: list[CaveatNote] = []
        where = view.locate(
            definition.line, note=_collector(placing), column_known=False
        )
        if items is None:
            items = _items_by_place(unit)
        item = items.get((entry.name.upper(), definition.line))
        # The cross-reference places every operand on its statement's
        # first line; ``ADD 1 TO`` / ``    CURR-AMT`` refers on the second.
        referring: list[CaveatNote] = []
        at: set[tuple[str, int]] = set()
        for ref in entry.references:
            located = view.locate(
                ref.location.line, note=_collector(referring), column_known=False
            )
            if located is not None:
                at.add((located["file"], located["line"]))
        lines: dict[str, set[int]] = {}
        if at:
            if starts is None:
                starts = _starts_by_file(view, unit)
            words = set(spellings(entry.name))
            for file, line in at:
                lines.setdefault(file, set()).update(
                    _token_lines(disk_lines(file), line, words, starts.get(file, set()))
                )
        ancestors = tuple(a.upper() for a in entry.ancestors)
        rows.append(
            ScopeRow(
                name=entry.name.upper(),
                names=spellings(entry.name),
                ancestors=ancestors,
                ancestor_names=tuple(spellings(a) for a in ancestors),
                where=None if where is None else where["file"],
                notes=tuple(_layout_notes(item) if item is not None else ()),
                references=tuple(
                    (file, tuple(sorted(found)))
                    for file, found in sorted(lines.items())
                ),
                caveats=tuple(placing),
                reference_caveats=tuple(referring),
            )
        )
    return rows


def _written_as(view: ParseView) -> dict[str, set[str]]:
    """Name in the expanded program -> the names a COPY ... REPLACING member
    spells it with (``CURR-AMT`` -> ``{":P:-AMT"}``)."""
    held: dict[str, set[str]] = {}
    replaced = getattr(view.result, "expansion_replaced_names", None) or {}
    for word, words in replaced.items():
        for new in words:
            held.setdefault(str(new).upper(), set()).add(str(word).upper())
    return held


def _layout_notes(item: Any) -> list[str]:
    """What, above or at *item*, makes "the record gets longer" uncertain."""

    notes: list[str] = []
    node = item
    while isinstance(node, CobolDataItem):
        if node.redefines:
            notes.append(
                f"{node.name} REDEFINES {node.redefines}: the record gets "
                "longer only if the redefining area becomes the larger one"
            )
        occurs = node.occurs_clause
        if occurs is not None and getattr(occurs, "depending_on", None):
            notes.append(
                f"{node.name} OCCURS DEPENDING ON {occurs.depending_on}: the "
                "record's length varies at run time"
            )
        node = node.parent
    return notes


def _code_of(line: str) -> str:
    """A source line's code: fixed-format areas off when the line looks
    fixed-format, comment lines blank, literals and ``*>`` comments out."""
    if len(line) > 6 and has_plain_sequence_area(line):
        if is_fixed_comment_line(line):
            return ""
        line = code_area(line)
    return _LITERAL_OR_COMMENT.sub(" ", line)


def _token_lines(
    lines: list[str], start: int, words: set[str], starts: set[int]
) -> set[int]:
    """Every line of the statement beginning on *start* that names one of
    *words*: *start* itself, then each following line up to the next line
    where a statement, paragraph or data item begins (*starts*).

    The cross-reference places every operand on its statement's first line
    and counts a name once per statement, so ``IF X(1:4) = A`` /
    ``AND X(6:2) = B`` and ``RIDFLD (X)`` / ``KEYLENGTH (LENGTH OF X)``
    are one reference each: the text, not the count, says which lines name
    it. Falls back to *start* when the text does not show it (a line the
    source map could not place, an odd layout)."""
    pattern = re.compile(
        r"(?<![A-Z0-9:\-])(?:"
        + "|".join(re.escape(w) for w in sorted(words, key=len, reverse=True))
        + r")(?![A-Z0-9:\-])",
        re.IGNORECASE,
    )
    found: set[int] = set()
    for number in range(start, min(start + _STATEMENT_SPAN, len(lines)) + 1):
        if number != start and number in starts:
            break
        if pattern.search(_code_of(lines[number - 1])):
            found.add(number)
    return found or {start}


def _starts_by_file(view: ParseView, unit: Any) -> dict[str, set[int]]:
    """Disk file -> the lines where one of *unit*'s statements, paragraphs,
    sections or data items begins: where the statement before ends."""

    kinds = (CobolStatement, CobolDataItem, CobolParagraph, CobolSection)
    scratch = _collector([])
    starts: dict[str, set[int]] = {}
    for node in unit.traverse_depth_first():
        if not isinstance(node, kinds):
            continue
        location = getattr(node, "location", None)
        if not isinstance(location, SourceLocation) or location.line <= 0:
            continue
        where = view.locate(location.line, note=scratch, column_known=False)
        if where is not None:
            starts.setdefault(where["file"], set()).add(where["line"])
    return starts


def file_rows(
    view: ParseView,
    shown: str,
    disk_lines: Callable[[str], list[str]] | None = None,
) -> list[tuple[str, list[ScopeRow]]]:
    """(unit name, its :class:`ScopeRow` per declared name) for each program
    unit of *view*, whose file is displayed as *shown*. *disk_lines* reads
    a displayed file's lines (default: through the view)."""
    if disk_lines is None:
        disk_lines = view.read_lines
    written_as = _written_as(view)
    out: list[tuple[str, list[ScopeRow]]] = []
    for unit in view.ast.program_units():
        name = (unit.program_name or Path(shown).stem).upper()
        out.append((name, _unit_rows(view, unit, written_as, disk_lines)))
    return out


@dataclass
class DerivedFacts:
    """Everything one file's parse gives the root-wide indexes, as plain
    data. The caller absorbs ``graph_part`` from its own
    ``CodebaseGraphBuilder`` (``builder`` given to :func:`derive_facts`)
    and stamps the parse itself."""

    display: str
    expanded: bool = False
    caveats: list[CaveatNote] = field(default_factory=list)
    units: list[UnitFacts] = field(default_factory=list)
    graph_part: Any = None
    lineage: list[LineageFacts] = field(default_factory=list)
    lineage_problems: list[str] = field(default_factory=list)
    health: list[dict[str, Any]] = field(default_factory=list)
    fingerprints: list[tuple[str, int, dict[str, Any]]] = field(default_factory=list)
    statements: list[StatementRow] = field(default_factory=list)
    scope: ScopeFacts | None = None
    scope_rows: list[tuple[str, list[ScopeRow]]] | None = None
    uses: list[dict[str, Any]] | None = None


def derive_facts(
    view: ParseView,
    *,
    display: str,
    path: str,
    builder: Any = None,
    context: Any = None,
) -> DerivedFacts:
    """The facts of one parsed file, from its single parse. *builder*, a
    ``CodebaseGraphBuilder`` when given, absorbs the file's graph part;
    *context*, the parse's shared root ``ProgramContext`` when the caller
    has one, is handed to it so the graph's value tracker runs are the
    ones already built (the view is expected to be seeded with the same
    root, so the rest of the derivation shares them too)."""

    facts = DerivedFacts(display=display)
    for caveat in view.caveats:
        if caveat not in facts.caveats:
            facts.caveats.append(caveat)
    facts.expanded = bool(view.source_map)
    if builder is not None:
        builder._reported_failures = set()
        facts.graph_part = builder.absorb(
            BatchResult(path=Path(path), result=view.result, read_error=None),
            context=context,
        )
    _scope_facts(view, facts)
    _unit_facts(view, facts)
    _lineage_facts(view, facts)
    _health_facts(view, facts)
    _statement_facts(view, facts)
    _uses_facts(view, facts)
    return facts


def _note(facts: DerivedFacts, note: CaveatNote) -> None:
    if note not in facts.caveats:
        facts.caveats.append(note)


def _failed(facts: DerivedFacts, what: str, exc: Exception) -> None:
    _note(
        facts,
        (
            "analyzer-failed",
            f"{facts.display}: {what} could not be analyzed: "
            f"{type(exc).__name__}: {exc}",
            f"cross-program answers miss what {facts.display} would add",
        ),
    )


def _scope_facts(view: ParseView, facts: DerivedFacts) -> None:
    """The file's :class:`ScopeFacts`; left None when a unit's declarations
    cannot be read, so the file is parsed whenever a field is asked about."""

    scope = ScopeFacts(is_copybook=view.is_copybook)
    scope.unresolved = [
        (detail, effect)
        for kind, detail, effect in view.caveats
        if kind == "unresolved-copybook"
    ]
    declared: set[str] = set()
    try:
        for unit in view.ast.program_units():
            scope.units.append(unit.program_name or "")
            declared |= XrefAnalyzer().declared_names(unit)
    except Exception:  # noqa: BLE001 -- change_scope then parses the file
        log.debug("declared names of %s not kept", facts.display, exc_info=True)
        return
    replaced = getattr(view.result, "expansion_replaced_names", None) or {}
    for word, words in replaced.items():
        if any(str(new).upper() in declared for new in words):
            declared.add(str(word).upper())
    scope.declared = frozenset(declared)
    facts.scope_rows = []
    if not view.is_copybook:
        try:
            facts.scope_rows = file_rows(view, facts.display)
        except Exception:  # noqa: BLE001 -- change_scope then parses the file
            log.debug("field references of %s not kept", facts.display, exc_info=True)
            return
    facts.scope = scope


def _unit_facts(view: ParseView, facts: DerivedFacts) -> None:

    notes: list[CaveatNote] = []
    note = _collector(notes)
    graph_ids = program_graph_ids(view.ast.program_units(), facts.display)
    for unit, depth in _units_with_depth(view.ast):
        unit_facts = UnitFacts(
            program_id=unit.program_name or "",
            file=facts.display,
            depth=depth,
            unit_kind=unit.unit_kind,
            graph_id=graph_ids.get(id(unit), ""),
            entries=_entry_names(unit),
        )
        try:
            unit_facts.calls = _calls(view, unit, _flow(view, unit), note)
        except Exception as exc:  # noqa: BLE001
            _failed(facts, "called programs", exc)
        try:
            unit_facts.services = unit_services(unit)
            unit_facts.commarea = unit_commarea(unit)
        except Exception as exc:  # noqa: BLE001
            _failed(facts, "services", exc)
        try:
            unit_facts.cics_files = cics_file_uses(view, unit, note)
        except Exception as exc:  # noqa: BLE001
            _failed(facts, "CICS file use", exc)
        facts.units.append(unit_facts)
    for caveat in notes:
        _note(facts, caveat)


def _lineage_facts(view: ParseView, facts: DerivedFacts) -> None:

    for unit, _depth in _units_with_depth(view.ast):
        name = unit.program_name or "<unnamed>"
        try:
            report = view.report(
                "lineage", unit, functools.partial(_field_flow, view.context(unit))
            )
            report = apply_source_map(report, view.source_map)
        except Exception as exc:  # noqa: BLE001
            _failed(facts, f"field lineage of {name}", exc)
            facts.lineage_problems.append(f"{facts.display}: {name}: no lineage report")
            continue
        data = report.to_dict()
        add_written_names(data, getattr(view.result, "expansion_replaced_names", None))
        program = str(data.get("program_id") or "").upper()
        entry = LineageFacts(program=program, report=data)
        entry.start_names = _start_names(unit)
        for edge in report.edges:
            line = edge.origin_line or edge.line
            if not line:
                continue
            file = view.display(edge.origin_file) if edge.origin_file else facts.display
            entry.edge_files.append(((program, line, edge.kind, edge.statement), file))
        facts.lineage.append(entry)


def _start_names(unit: Any) -> list[str] | None:

    try:
        return sorted(start_names(unit))
    except Exception:  # noqa: BLE001 -- value_reach then parses the unit
        log.debug("start names not read", exc_info=True)
        return None


def _health_facts(view: ParseView, facts: DerivedFacts) -> None:

    for unit, depth in _units_with_depth(view.ast):
        name = unit.program_name or "<unnamed>"
        try:
            redundancy = view.report(
                "redundancy", unit, functools.partial(_redundancy, view.context(unit))
            )
            debt = view.report(
                "debt",
                unit,
                functools.partial(_debt, view, unit, redundancy),
            )
        except Exception as exc:  # noqa: BLE001
            _failed(facts, f"health of {name}", exc)
            continue
        facts.health.append(
            {
                "program": unit.program_name,
                "unit_kind": unit.unit_kind,
                "file": facts.display,
                "depth": depth,
                "grade": debt.grade,
                "score": debt.score,
            }
        )
        fingerprints = stamp_report_origins(redundancy.to_dict(), view.source_map)
        if view.source_map:
            # A body COPYed under each program's own header is one source,
            # as in ``scan`` (#470).
            stamp_body_origins(fingerprints, view.source_map)
        facts.fingerprints.append((name, depth, fingerprints))


def _statement_facts(view: ParseView, facts: DerivedFacts) -> None:
    notes: list[CaveatNote] = []
    try:
        facts.statements = list(
            statement_rows(view, LineReader(view), _collector(notes))
        )
    except Exception as exc:  # noqa: BLE001
        _failed(facts, "statements", exc)
    for caveat in notes:
        _note(facts, caveat)


def _uses_facts(view: ParseView, facts: DerivedFacts) -> None:
    try:
        facts.uses = file_uses(view, facts.display, _collector([]))
    except Exception:  # noqa: BLE001 -- the JCL tools then parse the file
        log.debug("file uses of %s not kept", facts.display, exc_info=True)


@dataclass
class LineagePayload:
    """One file's lineage report as ``file_facts.lineage`` stores it: what
    ``reach --store-only`` needs, without the rest of the facts."""

    #: (PROGRAM-ID, report) of each unit, in order.
    lineage: list[tuple[str, dict[str, Any]]]
    #: PROGRAM-ID (upper-cased) -> nesting depth.
    depths: dict[str, int]
    #: Why a unit has no report, in order.
    problems: list[str]
    #: The stamps of every file and directory the parse read.
    stamps: dict[str, Any]


def lineage_payload(facts: DerivedFacts, stamps: dict[str, Any]) -> bytes:
    """*facts*' lineage report alone, zlib-pickled for ``file_facts.lineage``:
    a reader unpickles this instead of the whole :class:`DerivedFacts`, whose
    statements, scope rows and fingerprints it does not need."""
    return zlib.compress(
        pickle.dumps(
            {
                "lineage": [(e.program, e.report) for e in facts.lineage],
                "depths": {
                    u.program_id.upper(): u.depth for u in facts.units if u.program_id
                },
                "problems": facts.lineage_problems,
                "stamps": stamps,
            }
        ),
        6,
    )


def read_lineage_payload(blob: bytes) -> LineagePayload | None:
    """The :class:`LineagePayload` of a ``file_facts.lineage`` blob, or None
    when *blob* is not one (an older row's whole-facts payload, or a blob
    that cannot be read)."""
    try:
        held = pickle.loads(zlib.decompress(blob))
        return LineagePayload(
            lineage=[(str(program), report) for program, report in held["lineage"]],
            depths={str(name): int(depth) for name, depth in held["depths"].items()},
            problems=list(held["problems"]),
            stamps=dict(held["stamps"]),
        )
    except (
        zlib.error,
        pickle.UnpicklingError,
        ValueError,
        TypeError,
        KeyError,
        AttributeError,
    ):
        return None


@dataclass
class ScopePayload:
    """One file's scope as ``file_facts.scope`` stores it: what
    ``change_scope``'s fill writes into ``scope_files`` from, without the
    rest of the facts."""

    #: The stamps of every file and directory the parse read.
    stamps: dict[str, Any]
    display: str
    #: (kind, detail, effect) per caveat the parse and derivation raised.
    caveats: list[CaveatNote]
    #: What ``change_scope`` needs to leave the file unparsed; None when
    #: the scope could not be read.
    scope: ScopeFacts | None
    #: (program unit name, its scope rows) per unit; None when there are
    #: none to keep.
    scope_rows: list[tuple[str, list[ScopeRow]]] | None
    statements: list[StatementRow]
    uses: list[dict[str, Any]] | None


def scope_payload(facts: DerivedFacts, stamps: dict[str, Any]) -> bytes:
    """*facts*' scope alone, zlib-pickled for ``file_facts.scope``: a
    reader unpickles this instead of the whole :class:`DerivedFacts`, whose
    lineage, health and fingerprints ``change_scope`` does not need."""
    return zlib.compress(
        pickle.dumps(
            {
                "stamps": stamps,
                "display": facts.display,
                "caveats": facts.caveats,
                "scope": facts.scope,
                "scope_rows": facts.scope_rows,
                "statements": facts.statements,
                "uses": facts.uses,
            }
        ),
        6,
    )


def read_scope_payload(blob: bytes) -> ScopePayload | None:
    """The :class:`ScopePayload` of a ``file_facts.scope`` blob, or None
    when *blob* is not one (an older row's whole-facts payload, or a blob
    that cannot be read)."""
    try:
        held = pickle.loads(zlib.decompress(blob))
        return ScopePayload(
            stamps=dict(held["stamps"]),
            display=str(held["display"]),
            caveats=list(held["caveats"]),
            scope=held["scope"],
            scope_rows=held["scope_rows"],
            statements=list(held["statements"]),
            uses=held["uses"],
        )
    except (
        zlib.error,
        pickle.UnpicklingError,
        ValueError,
        TypeError,
        KeyError,
        AttributeError,
    ):
        return None


def core_payload(facts: DerivedFacts, stamps: dict[str, Any], path: str) -> bytes:
    """*facts* without its heavy fields, zlib-compressed JSON for
    ``file_facts.core``: the shape ``lucille.workspace.agent.facts_json``
    encodes for a ``FileFacts``, built here from the derivation itself so
    a reader decodes it instead of unpickling the whole facts. *path* is
    the file's on-disk path, as the facts store keys its rows by it."""
    scope = facts.scope
    return _json_blob(
        {
            "path": path,
            "display": facts.display,
            "stamps": {
                name: None if stamp is None else list(stamp)
                for name, stamp in stamps.items()
            },
            "failed": None,
            "caveats": [
                [kind, detail, effect] for kind, detail, effect in facts.caveats
            ],
            "units": [asdict(unit) for unit in facts.units],
            "graph_part": (
                None
                if facts.graph_part is None
                else graph_part_to_json(facts.graph_part)
            ),
            "expanded": facts.expanded,
            "health": facts.health,
            "fingerprints": [list(entry) for entry in facts.fingerprints],
            "scope": None
            if scope is None
            else {
                "is_copybook": scope.is_copybook,
                "units": scope.units,
                "declared": sorted(scope.declared),
                "unresolved": [list(pair) for pair in scope.unresolved],
            },
            "uses": facts.uses,
        }
    )


def heavy_payload(facts: DerivedFacts) -> bytes:
    """The heavy fields of *facts* (lineage, lineage problems and
    statements), zlib-compressed JSON for ``file_facts.heavy``, in the
    shape ``lucille.workspace.agent.facts_json.encode_heavy`` writes."""
    return _json_blob(
        {
            "lineage": [
                {
                    "program": entry.program,
                    "report": entry.report,
                    "edge_files": [[list(key), file] for key, file in entry.edge_files],
                    "start_names": entry.start_names,
                }
                for entry in facts.lineage
            ],
            "lineage_problems": facts.lineage_problems,
            "statements": [asdict(row) for row in facts.statements],
        }
    )


def _json_blob(value: dict[str, Any]) -> bytes:
    return zlib.compress(json.dumps(value).encode("utf-8"), 6)
