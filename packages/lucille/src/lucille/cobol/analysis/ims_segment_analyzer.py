"""
IMS DLI segment name analyzer.

Analyzes COBOL programs that use the IMS DLI (Data Language Interface) to
identify the IMS database segment names accessed by each call to CBLTDLI,
AIBTDLI, or CEETDLI.  The analysis is entirely static: segment names are
extracted from the first 8 bytes of SSA (Segment Search Argument) data-item
definitions and, when those bytes are set dynamically, from MOVE-statement
value tracking.

IMS DLI CALL parameter convention
----------------------------------
    CALL 'CBLTDLI' USING func-code   <- 1st  : function code (GU, ISRT, …)
                          pcb-name    <- 2nd  : PCB (database view)
                          io-area     <- 3rd  : data area for segment I/O
                          ssa-1       <- 4th+ : Segment Search Arguments
                          ssa-2
                          ...

The segment name is *always* the first 8 bytes of an SSA.  Unqualified SSAs
consist only of those 8 bytes plus a trailing space; qualified SSAs follow
with a parenthesised field/operator/value expression.
"""

import re
from collections.abc import Iterator, Mapping
from dataclasses import dataclass, field
from typing import Any

from lucille.core.wrappers import DLI, Wrapper

from ..dialects.ibm_enterprise import IBMEnterpriseCobol
from ..models.ast_base import ASTNode, SourceLocation
from ..models.data_items import CobolDataItem
from ..models.program import CobolProgram
from ..models.statements import CallStatement, EntryStatement, MoveStatement
from ..models.walk import own_statements
from ._names import base_data_name
from .caveats import input_caveats, merge_caveats

# ── Constants ────────────────────────────────────────────────────────────────

# Every DL/I call function code, from the one list the dialect keeps (#595):
# a third copy here had lost ROLB / CHNG / INQY / LOG / ... and carried the
# non-call ROLLB.
_IMS_FUNCTION_CODES: frozenset[str] = IBMEnterpriseCobol.IMS_COMMANDS

# Positional indices within the USING parameter list
_PARAM_FUNC_CODE = 0
_PARAM_PCB = 1
_PARAM_IO_AREA = 2
_PARAM_SSA_START = 3

# Segment name occupies the first 8 bytes of every SSA
_SSA_SEGMENT_NAME_LEN = 8
# Most segment-name combinations a split SSA is resolved to before giving up
# (several MOVEs into each of several leaves multiply).
_MAX_SEGMENT_CANDIDATES = 16

# Interfaces that accept an optional leading parameter-count operand
# (`CALL 'CBLTDLI' USING parmcount, function, ...`). CEETDLI takes none.
_PARMCOUNT_INTERFACES: frozenset[str] = frozenset({"CBLTDLI", "AIBTDLI"})
#: Integer USAGE clauses valid for a picture-less parameter-count operand.
_INTEGER_USAGES: frozenset[str] = frozenset(
    {
        "BINARY",
        "BINARY-CHAR",
        "BINARY-SHORT",
        "BINARY-LONG",
        "BINARY-DOUBLE",
        "COMP",
        "COMP-4",
        "COMP-5",
        "COMPUTATIONAL",
        "COMPUTATIONAL-4",
        "COMPUTATIONAL-5",
    }
)
#: The group names an ``OF``/``IN`` qualifier chain names in a MOVE target.
_QUALIFIER_RE = re.compile(r"\b(?:OF|IN)\s+([A-Za-z0-9][A-Za-z0-9-]*)", re.IGNORECASE)
_NUMERIC_PICTURE_RE = re.compile(r"^S?[9()0-9]+$")


# ── Result dataclass ──────────────────────────────────────────────────────────


@dataclass
class IMSDLICall:
    """Analysis result for a single IMS DLI CALL statement.

    Attributes:
        location:          Source location of the CALL statement.
        interface:         IMS interface name without quotes (e.g. ``"CBLTDLI"``).
        function_code:     Resolved DLI verb (e.g. ``"GU"``, ``"ISRT"``), or
                           ``None`` when it cannot be determined statically.
        function_code_var: Name of the variable that holds the function code.
        pcb_name:          Variable name of the PCB parameter.
        io_area_name:      Variable name of the I/O area parameter.
        ssa_names:         Variable names of the SSA parameters (may be empty).
        segment_names:     Resolved segment names in the same order as
                           *ssa_names*.  An entry is ``None`` when the name
                           cannot be determined statically.
    """

    location: SourceLocation
    interface: str
    function_code: str | None
    function_code_var: str | None
    pcb_name: str | None
    io_area_name: str | None
    ssa_names: list[str] = field(default_factory=list)
    segment_names: list[str | None] = field(default_factory=list)

    @property
    def primary_segment(self) -> str | None:
        """The target segment: the one the call retrieves, inserts or replaces.

        In DL/I the **last** SSA (or ``SEGMENT(...)`` option) names the
        target; the earlier ones only qualify the path down to it. ``None``
        when there is no segment, or when the last one could not be resolved
        statically -- an earlier, resolved name is a parent, never the
        target, so it is not reported in its place.
        """
        return self.segment_names[-1] if self.segment_names else None


@dataclass
class IMSEntryPoint:
    """An ENTRY 'DLITCBL' declaration — the IMS batch program entry point.

    Attributes:
        entry_name:  Always ``"DLITCBL"`` (normalised to uppercase).
        pcb_names:   PCB parameter names from the USING clause, in order
                     (IO-PCB first, then DB-PCBs / alternate PCBs).
        location:    Source location of the ENTRY statement.
    """

    entry_name: str
    pcb_names: list[str] = field(default_factory=list)
    location: SourceLocation | None = None


def _location_dict(loc: SourceLocation | None) -> dict[str, int] | None:
    return None if loc is None else {"line": loc.line, "column": loc.column}


@dataclass
class IMSDLIReport:
    """One program's DL/I picture: what :meth:`IMSSegmentAnalyzer.report`
    returns, and what the ``ims-dli`` command prints.

    Attributes:
        is_ims_program: The program declares IMS or calls an IMS interface.
        entry_points: Every ``ENTRY 'DLITCBL'``.
        calls: One :class:`IMSDLICall` per DL/I CALL.
        caveats: What could not be determined statically (see
            :mod:`.caveats`): function codes and segment names left
            ``None``, COPY members not expanded.
    """

    is_ims_program: bool
    entry_points: list[IMSEntryPoint] = field(default_factory=list)
    calls: list[IMSDLICall] = field(default_factory=list)
    caveats: list[str] = field(default_factory=list)

    @property
    def all_segments(self) -> list[str]:
        """Sorted distinct resolved segment names."""
        return sorted(
            {name for call in self.calls for name in call.segment_names if name}
        )

    def to_dict(self) -> dict[str, Any]:
        return {
            "is_ims_program": self.is_ims_program,
            "entry_points": [
                {
                    "entry_name": ep.entry_name,
                    "pcb_names": ep.pcb_names,
                    "location": _location_dict(ep.location),
                }
                for ep in self.entry_points
            ],
            "dli_call_count": len(self.calls),
            "all_segments": self.all_segments,
            "dli_calls": [
                {
                    "interface": c.interface,
                    "function_code": c.function_code,
                    "function_code_var": c.function_code_var,
                    "pcb_name": c.pcb_name,
                    "io_area_name": c.io_area_name,
                    "ssa_names": c.ssa_names,
                    "segment_names": c.segment_names,
                    "primary_segment": c.primary_segment,
                    "location": _location_dict(c.location),
                }
                for c in self.calls
            ],
            "caveats": list(self.caveats),
        }


def _unresolved_call_caveats(calls: list[IMSDLICall]) -> list[str]:
    """One sentence each for function codes and segment names left None."""
    codes = [c for c in calls if c.function_code is None]
    segments = [c for c in calls if any(name is None for name in c.segment_names)]
    caveats: list[str] = []
    if codes:
        lines = ", ".join(str(c.location.line) for c in codes)
        caveats.append(
            f"{len(codes)} DL/I call(s) whose function code is not known "
            f"statically (line {lines})"
        )
    if segments:
        lines = ", ".join(str(c.location.line) for c in segments)
        caveats.append(
            f"{len(segments)} DL/I call(s) with a segment name not known "
            f"statically (line {lines}); all_segments leaves it out"
        )
    return caveats


# ── Analyzer ─────────────────────────────────────────────────────────────────


class IMSSegmentAnalyzer:
    """Resolve IMS segment names for every DLI CALL in a COBOL program.

    The analyzer performs three passes over the AST:

    1. **Data collection** – record every ``CobolDataItem`` and its VALUE clause.
    2. **MOVE tracking** – propagate literal values through MOVE statements so
       that dynamically-assigned SSA names can also be resolved.
    3. **DLI call analysis** – for each CALL to an IMS interface, map the SSA
       parameters to segment names using the information gathered above.

    Example::

        from lucille.cobol import parse_cobol
        from lucille.cobol.analysis import IMSSegmentAnalyzer

        result = parse_cobol(source)
        analyzer = IMSSegmentAnalyzer()
        dli_calls = analyzer.analyze(result.ast)

        for call in dli_calls:
            print(call.interface, call.function_code, call.segment_names)

        all_segments = analyzer.get_all_segment_names(dli_calls)

    *wrappers* are the site's own front ends to DL/I (the ``[wrappers]``
    tables of ``lucille.toml``, :mod:`lucille.core.wrappers`), by program
    name: a CALL to one is read like a CALL to ``CBLTDLI``, with the
    arguments where its table says they are.
    """

    def __init__(self, wrappers: Mapping[str, Wrapper] | None = None) -> None:
        self._wrappers: dict[str, Wrapper] = {
            name.upper(): wrapper
            for name, wrapper in (wrappers or {}).items()
            if wrapper.wraps == DLI
        }
        self._data_items: dict[str, CobolDataItem] = {}
        self._all_data_items: dict[str, list[CobolDataItem]] = {}
        self._variable_values: dict[str, set[str]] = {}
        # Values a variable received via MOVE only (no VALUE clauses).
        # Needed by the group-SSA segment-name merge: VALUE clauses are
        # keyed by bare name, so two SSAs whose child fields share a name
        # (both called SSA-SEG-NAME, qualified differently) would cross-
        # contaminate each other's static values if merged from
        # _variable_values.
        self._moved_values: dict[str, set[str]] = {}
        # ``MOVE 'ORDER' TO SEG-NAME OF SSA2``: bare target name -> (its
        # OF/IN qualifiers, the values moved), so the move lands on the SSA
        # it names rather than on no SSA at all (the qualified text never
        # matched a child's bare name) or on every same-named child.
        self._qualified_moves: dict[str, list[tuple[frozenset[str], set[str]]]] = {}

    # ── Public API ───────────────────────────────────────────────────────────

    def analyze(self, ast: CobolProgram) -> list[IMSDLICall]:
        """Analyze *ast* and return one :class:`IMSDLICall` per DLI CALL.

        Args:
            ast: Parsed COBOL program AST.

        Returns:
            List of :class:`IMSDLICall` objects in source order.
        """
        self._data_items = {}
        self._all_data_items = {}
        self._variable_values = {}
        self._moved_values = {}
        self._qualified_moves = {}

        self._collect_data_items(ast)
        self._track_move_statements(ast)
        return self._build_dli_calls(ast)

    def report(self, ast: CobolProgram) -> IMSDLIReport:
        """The whole DL/I picture of *ast*, with its caveats: entry points,
        calls and resolved segments (what the ``ims-dli`` command prints)."""
        calls = self.analyze(ast)
        entry_points = self.get_entry_points(ast)
        own_ids = {id(s) for s in own_statements(ast)}
        is_ims = (
            bool(calls)
            or bool(entry_points)
            or any(id(s) in own_ids for s in ast.get_ims_statements())
            or any(id(s) in own_ids for s in ast.get_ims_interface_calls())
        )
        return IMSDLIReport(
            is_ims_program=is_ims,
            entry_points=entry_points,
            calls=calls,
            caveats=merge_caveats(input_caveats(ast), _unresolved_call_caveats(calls)),
        )

    def get_all_segment_names(self, results: list[IMSDLICall]) -> list[str]:
        """Return a sorted list of all distinct resolved segment names.

        Args:
            results: Output of :meth:`analyze`.

        Returns:
            Sorted list of unique, non-``None`` segment names.
        """
        names: set[str] = set()
        for r in results:
            for name in r.segment_names:
                if name:
                    names.add(name)
        return sorted(names)

    def get_entry_points(self, ast: CobolProgram) -> list[IMSEntryPoint]:
        """Return all ENTRY 'DLITCBL' declarations found in *ast*.

        Each returned :class:`IMSEntryPoint` captures the entry name (always
        ``"DLITCBL"``) and the PCB parameter list from the USING clause, which
        identifies the program as an IMS DL/I batch transaction entry point.

        Args:
            ast: Parsed COBOL program AST.

        Returns:
            List of :class:`IMSEntryPoint` objects in source order.
        """

        points: list[IMSEntryPoint] = []
        for stmt in own_statements(ast):
            if (
                isinstance(stmt, EntryStatement)
                and (stmt.entry_name or "").upper() == "DLITCBL"
            ):
                points.append(
                    IMSEntryPoint(
                        entry_name=stmt.entry_name.upper(),  # type: ignore[union-attr]
                        pcb_names=list(stmt.using_parameters),
                        location=stmt.location,
                    )
                )
        return points

    # ── Pass 1: collect data items ───────────────────────────────────────────

    def _collect_data_items(self, node: ASTNode) -> None:
        if isinstance(node, CobolDataItem) and node.name:
            key = node.name.upper()
            self._data_items[key] = node
            self._all_data_items.setdefault(key, []).append(node)
            if node.value_clause is not None:
                raw = str(node.value_clause).strip()
                if raw.upper() not in _FIGURATIVE_CONSTANTS and raw.upper() not in (
                    "QUOTE",
                    "QUOTES",
                    "NULL",
                    "NULLS",
                ):
                    value = raw.strip("\"'")
                    self._variable_values.setdefault(key, set()).add(value)

        if hasattr(node, "children"):
            for child in node.children:
                if isinstance(child, CobolProgram):
                    continue
                self._collect_data_items(child)

    # ── Pass 2: track MOVE statements ───────────────────────────────────────

    def _track_move_statements(self, node: ASTNode) -> None:
        """Propagate values through every ``MOVE`` as a fixpoint (#865).

        A single pass in source order misses a MOVE into the source variable
        that is written further down but runs first (an init paragraph placed
        below the paragraph that PERFORMs it). So every MOVE is collected
        first and the propagation repeats until no value set grows; the sets
        only grow and are bounded by the program's literals, so it ends.
        """
        moves: list[tuple[str, list[str]]] = []
        self._collect_moves(node, moves)

        changed = True
        while changed:
            changed = False
            for source, targets in moves:
                values = self._move_source_values(source)
                if not values:
                    continue
                for tgt in targets:
                    known = self._variable_values.setdefault(tgt.upper(), set())
                    if not values <= known:
                        known.update(values)
                        changed = True

        for source, targets in moves:
            values = self._move_source_values(source)
            if not values:
                continue
            for tgt in targets:
                qualifiers = frozenset(q.upper() for q in _QUALIFIER_RE.findall(tgt))
                if qualifiers:
                    base = base_data_name(tgt).upper()
                    self._qualified_moves.setdefault(base, []).append(
                        (qualifiers, set(values))
                    )
                else:
                    self._moved_values.setdefault(tgt.upper(), set()).update(values)

    def _collect_moves(self, node: ASTNode, moves: list[tuple[str, list[str]]]) -> None:
        if isinstance(node, CobolProgram):
            for stmt in own_statements(node):
                if isinstance(stmt, MoveStatement) and stmt.source and stmt.targets:
                    moves.append((stmt.source, list(stmt.targets)))
            return
        if isinstance(node, MoveStatement) and node.source and node.targets:
            moves.append((node.source, list(node.targets)))
        if hasattr(node, "children"):
            for child in node.children:
                if isinstance(child, CobolProgram):
                    continue
                self._collect_moves(child, moves)

    def _move_source_values(self, source: str) -> set[str]:
        src_key = source.upper()
        if src_key in self._variable_values:
            # Propagate known values from source variable to targets
            return set(self._variable_values[src_key])
        # Only propagate when source is a genuine literal (quoted string,
        # numeric, or figurative constant).  Bare identifiers with no known
        # value are unresolved variable references; recording their name as a
        # value would cause false segment-name resolution (e.g. "WS-SEG" ->
        # segment "WS-SEG").
        literal = _extract_literal(source)
        return {literal} if literal is not None else set()

    # ── Pass 3: build IMSDLICall results ─────────────────────────────────────

    def _build_dli_calls(self, ast: CobolProgram) -> list[IMSDLICall]:
        own = own_statements(ast)
        own_ids = {id(s) for s in own}
        results: list[IMSDLICall] = self._build_exec_dli_calls(own)
        direct = [s for s in ast.get_ims_interface_calls() if id(s) in own_ids]
        results.extend(self._build_wrapper_calls(own, {id(s) for s in direct}))
        for stmt in direct:
            if not isinstance(stmt, CallStatement):
                # Bare CobolStatement stubs (e.g. from unit-test fixtures) are
                # skipped; only fully-parsed CallStatement nodes are processed.
                continue

            params = stmt.using_parameters
            interface = (_strip_quotes(stmt.called_program or "") or "").upper()
            if (
                interface in _PARMCOUNT_INTERFACES
                and params
                and self._is_parmcount(params[0].name)
            ):
                # `CALL 'CBLTDLI' USING parmcount, function, pcb, ...`: the
                # optional leading count shifts every positional operand.
                params = params[1:]
            func_var = (
                params[_PARAM_FUNC_CODE].name
                if len(params) > _PARAM_FUNC_CODE
                else None
            )
            pcb_name = params[_PARAM_PCB].name if len(params) > _PARAM_PCB else None
            io_area = (
                params[_PARAM_IO_AREA].name if len(params) > _PARAM_IO_AREA else None
            )
            ssa_names = [p.name for p in params[_PARAM_SSA_START:]]

            results.append(
                IMSDLICall(
                    location=stmt.location,
                    interface=interface,
                    function_code=self._resolve_func_code(func_var),
                    function_code_var=func_var,
                    pcb_name=pcb_name,
                    io_area_name=io_area,
                    ssa_names=ssa_names,
                    segment_names=[self._resolve_ssa_segment(n) for n in ssa_names],
                )
            )
        results.sort(key=lambda call: (call.location.line, call.location.column))
        return results

    def _build_wrapper_calls(
        self, statements: list[Any], direct: set[int]
    ) -> list[IMSDLICall]:
        """One :class:`IMSDLICall` per CALL to a declared wrapper, read with
        the wrapper's argument positions and fixed values. *direct* are the
        CALLs already read as an IBM interface (by ``id``)."""
        if not self._wrappers:
            return []
        calls: list[IMSDLICall] = []
        for stmt in statements:
            if not isinstance(stmt, CallStatement) or id(stmt) in direct:
                continue
            wrapper = self._wrapper_of(stmt)
            if wrapper is None:
                continue
            names = [p.name for p in stmt.using_parameters]

            def arg(position: int | None, names: list[str] = names) -> str | None:
                if position is None or position > len(names):
                    return None
                return names[position - 1]

            func_var = arg(wrapper.function_arg)
            ssa_names = wrapper.ssa_arguments(names)
            segments: list[str | None] = [
                self._resolve_ssa_segment(n) for n in ssa_names
            ]
            if wrapper.segments:
                # Fixed segments stand in for the SSAs the caller never
                # passes, so the call does not read as an unqualified one.
                ssa_names = list(wrapper.segments)
                segments = list(wrapper.segments)
            calls.append(
                IMSDLICall(
                    location=stmt.location,
                    interface=wrapper.program,
                    function_code=wrapper.function or self._resolve_func_code(func_var),
                    function_code_var=func_var,
                    pcb_name=arg(wrapper.pcb_arg),
                    io_area_name=arg(wrapper.io_area_arg),
                    ssa_names=ssa_names,
                    segment_names=segments,
                )
            )
        return calls

    def _wrapper_of(self, stmt: CallStatement) -> Wrapper | None:
        """The declared wrapper *stmt* calls: by its literal name, or, for
        ``CALL variable``, by a value the variable can hold."""
        target = (_strip_quotes(stmt.called_program or "") or "").strip().upper()
        if not stmt.is_dynamic:
            return self._wrappers.get(target)
        values = [*stmt.possible_values, *sorted(self._variable_values.get(target, ()))]
        for value in values:
            found = self._wrappers.get(value.strip(" '\"").upper())
            if found is not None:
                return found
        return None

    def _build_exec_dli_calls(self, statements: list[Any]) -> list[IMSDLICall]:
        """One :class:`IMSDLICall` per ``EXEC DLI`` statement.

        The command-level interface names everything the CALL form hides
        in an SSA: the function is the command word, the PCB is
        ``USING PCB(n)``, the I/O area is ``INTO(...)`` / ``FROM(...)`` and
        each ``SEGMENT(name)`` option names a segment on the path. Program
        control commands (``SCHD``, ``TERM``, ``CHKP``, ...) are reported
        too, with no segment, so a program's full DL/I surface is visible.

        ``SEGMENT((area))`` -- the doubled parentheses -- names a data area
        holding the segment name rather than the name itself; it is resolved
        through the area's VALUE / MOVEs like an SSA, or ``None`` when its
        content is unknown.
        """
        calls: list[IMSDLICall] = []
        for stmt in statements:
            if type(stmt).__name__ != "ExecImsStatement":
                continue
            command = (getattr(stmt, "ims_command", "") or "").upper()
            if not command:
                continue
            pcb_name: str | None = None
            io_area: str | None = None
            segments: list[str | None] = []
            for argument in getattr(stmt, "arguments", None) or []:
                keyword, _, rest = argument.partition("(")
                keyword = keyword.strip().upper()
                value = rest[:-1].strip() if rest.endswith(")") else rest.strip()
                if keyword == "PCB" and value:
                    pcb_name = f"PCB({value})"
                elif keyword in ("INTO", "FROM") and value and io_area is None:
                    io_area = value
                elif keyword == "SEGMENT" and value:
                    if value.startswith("(") and value.endswith(")"):
                        area = value[1:-1].strip()
                        segments.append(self._resolve_ssa_segment(area))
                    else:
                        segments.append(value.upper())
            calls.append(
                IMSDLICall(
                    location=stmt.location,
                    interface="EXEC DLI",
                    function_code=command,
                    function_code_var=None,
                    pcb_name=pcb_name,
                    io_area_name=io_area,
                    ssa_names=[],
                    segment_names=segments,
                )
            )
        return calls

    # ── Resolution helpers ───────────────────────────────────────────────────

    def _lookup_data_item(self, name: str) -> CobolDataItem | None:
        """Resolve *name* (bare, ``OF``/``IN``-qualified, or subscripted) to its item."""
        base = base_data_name(name).strip().upper()
        qualifiers = frozenset(q.upper() for q in _QUALIFIER_RE.findall(name))
        if qualifiers:
            for item in self._all_data_items.get(base, ()):
                if qualifiers <= _ancestors_upper(item):
                    return item
        return self._data_items.get(base)

    def _item_moved_values(self, item: CobolDataItem, base: str) -> set[str]:
        """Values MOVEd into *item* via unqualified or matching qualified MOVEs."""
        values = set(self._moved_values.get(base, set()))
        ancestors = _ancestors_upper(item)
        for qualifiers, moved in self._qualified_moves.get(base, ()):
            if qualifiers <= ancestors:
                values |= moved
        return values

    def _is_parmcount(self, name: str | None) -> bool:
        """True when *name* is the optional leading parameter-count operand.

        IMS takes it as a binary fullword (``PIC S9(9) BINARY`` or
        ``USAGE BINARY-LONG``), while a function code is always 4 alphanumeric
        bytes, so a numeric literal, a purely numeric PICTURE, or a pictureless
        integer USAGE item can only be the count.
        """
        if not name:
            return False
        text = name.strip()
        if text.lstrip("+-").isdigit():
            return True
        item = self._lookup_data_item(text)
        if item is None:
            return False
        if item.picture_clause is not None:
            return bool(_NUMERIC_PICTURE_RE.match(item.picture_clause.pattern.upper()))
        return (
            not _storage_children(item)
            and (item.usage or "").upper() in _INTEGER_USAGES
        )

    def _func_code_candidates(self, normalized: str) -> set[str]:
        """Collect raw candidate strings for function-code operand *normalized*."""
        raw: set[str] = set(self._variable_values.get(normalized, set()))
        base = base_data_name(normalized).strip().upper()
        item = self._lookup_data_item(normalized)
        if item is not None:
            if item.value_clause is not None:
                raw.add(str(item.value_clause).strip().strip("\"'"))
            raw |= self._item_moved_values(item, base)
        elif base != normalized:
            raw |= self._variable_values.get(base, set())
        return raw

    def _resolve_func_code(self, var_name: str | None) -> str | None:
        """Resolve a function-code variable/literal to an IMS verb like ``"GU"``."""
        if not var_name:
            return None

        # Case 1: quoted inline literal (e.g. USING "'GU  '" still with quotes)
        stripped_of_quotes = _strip_quotes(var_name)
        if stripped_of_quotes != var_name.strip():  # quotes were present
            return stripped_of_quotes.strip().upper() or None

        # Case 2: unquoted literal whose quotes the CALL parser already stripped
        # (e.g. USING 'GU  ' in COBOL arrives here as var_name="GU  ").
        # Recognise it directly when the normalised value is a known DLI verb.
        normalized = var_name.strip().upper()
        if normalized in _IMS_FUNCTION_CODES:
            return normalized

        # Case 3: variable name – look up its tracked values. Every value the
        # variable can hold is a candidate (``A/B`` when several); only one
        # that cannot be a function code at all -- blank, or a figurative
        # constant such as ``VALUE SPACES`` -- is dropped. Keeping only the
        # values in the function-code list dropped every real code missing
        # from that list, so ``VALUE 'GU'`` + ``MOVE 'ROLB'`` read as GU (#595).
        raw_values = self._func_code_candidates(normalized)
        if raw_values:
            pool = {
                candidate
                for candidate in (v.strip().upper() for v in raw_values)
                if candidate
                and candidate not in _FIGURATIVE_CONSTANTS
                and candidate.strip("\x00\xff")
            }
            if pool:
                return "/".join(sorted(pool)) if len(pool) > 1 else next(iter(pool))
        return None

    def _resolve_ssa_segment(self, ssa_var: str) -> str | None:
        """Return the segment name (first 8 bytes) for *ssa_var*, or ``None``."""
        if not ssa_var:
            return None
        var = ssa_var.strip().upper()
        base = base_data_name(var).strip().upper()

        item = self._lookup_data_item(var)
        if item is not None:
            # Group item: the segment name is the first 8 bytes of its
            # leaves -- usually one child, but it may be split across several
            # fields or sit in a nested sub-group. Each leaf's static VALUE is
            # merged with any MOVE-tracked values on it -- programs routinely
            # MOVE a new segment name into the child (MOVE 'SEGB' TO
            # SSA1-SEG-NAME), and reporting only the static VALUE would state
            # a stale name with full confidence. Multiple candidates use the
            # "/" convention.
            if _storage_children(item):
                candidates = self._group_segment_candidates(item, base)
                if candidates:
                    return _join_candidates(candidates)

            # Elementary item: VALUE clause holds the whole SSA; take first 8
            # bytes, merged with any MOVE into it -- the same rule as a
            # group's leaves (a VALUE overwritten by a MOVE is stale).
            if item.value_clause is not None:
                width = _item_width(item)
                raw_values = {_value_text(item.value_clause, width)}
                raw_values |= self._item_moved_values(item, base)
                names = {
                    v[:_SSA_SEGMENT_NAME_LEN].rstrip()
                    for v in raw_values
                    if v[:_SSA_SEGMENT_NAME_LEN].rstrip()
                }
                return _join_candidates(names) if names else None

        # Fall back to MOVE-tracked values (dynamic assignment). Mirrors
        # `_resolve_func_code`'s handling of a multi-valued variable: report
        # every candidate rather than silently picking one, so a variable
        # set to different segment names on different branches doesn't read
        # as a single certain answer.
        tracked = self._variable_values.get(var) or self._variable_values.get(base)
        if tracked:
            moved = sorted(
                {
                    v[:_SSA_SEGMENT_NAME_LEN].rstrip()
                    for v in tracked
                    if v[:_SSA_SEGMENT_NAME_LEN].rstrip()
                }
            )
            if moved:
                return "/".join(moved) if len(moved) > 1 else moved[0]

        return None

    def _group_segment_candidates(self, group: CobolDataItem, ssa: str) -> set[str]:
        """Segment names the first 8 bytes of group SSA *ssa* can hold.

        The segment name is the first 8 *bytes* of the SSA, not its first
        child: a program may split it across several elementary fields
        (``05 SEG-A PIC X(4) VALUE 'CUST'. 05 SEG-B PIC X(4) VALUE 'OMER'.``)
        or nest it inside a sub-group (``05 SSA-KEY. 10 SSA-SEG PIC X(8)``).
        The leaves are walked in storage order, each contributing its VALUE
        and the values MOVEd into it (padded/cut to its width), until 8
        bytes are known. Several candidates per leaf combine (bounded by
        ``_MAX_SEGMENT_CANDIDATES``); a leaf whose bytes are unknown before
        the 8th byte leaves the name unresolved (empty set) rather than
        reporting a truncated one.
        """
        prefixes: set[str] = {""}
        initial_scope = frozenset({ssa}) | _ancestors_upper(group)
        for leaf, scope in self._ssa_leaves(group, initial_scope):
            width = _item_width(leaf)
            values = self._leaf_values(leaf, scope, width)
            if not values:
                return set()
            prefixes = {p + v for p in prefixes for v in values}
            if len(prefixes) > _MAX_SEGMENT_CANDIDATES:
                return set()
            if width is None or all(len(p) >= _SSA_SEGMENT_NAME_LEN for p in prefixes):
                break
        return {
            p[:_SSA_SEGMENT_NAME_LEN].rstrip()
            for p in prefixes
            if p[:_SSA_SEGMENT_NAME_LEN].rstrip()
        }

    def _ssa_leaves(
        self, group: CobolDataItem, scope: frozenset[str]
    ) -> Iterator[tuple[CobolDataItem, frozenset[str]]]:
        """Yield *group*'s storage in order, with the names that qualify it.

        A sub-group that itself has a VALUE or received a MOVE is yielded
        whole (its bytes are known as one run); any other sub-group is
        descended into. REDEFINES entries overlay storage already yielded
        and are skipped.
        """
        for child in _storage_children(group):
            if child.redefines:
                continue
            if _storage_children(child) and not self._has_own_values(child, scope):
                inner = scope | {(child.name or "").upper()}
                yield from self._ssa_leaves(child, inner)
            else:
                yield child, scope

    def _has_own_values(self, item: CobolDataItem, scope: frozenset[str]) -> bool:
        return bool(self._leaf_values(item, scope, None))

    def _leaf_values(
        self, leaf: CobolDataItem, scope: frozenset[str], width: int | None
    ) -> set[str]:
        """The byte strings *leaf* can hold: its VALUE plus MOVEs into it."""
        raw: set[str] = set()
        if leaf.value_clause is not None:
            raw.add(_value_text(leaf.value_clause, width))
        if not leaf.is_filler and leaf.name:
            name = leaf.name.upper()
            raw |= self._moved_values.get(name, set())
            for qualifiers, values in self._qualified_moves.get(name, []):
                if qualifiers <= scope:
                    raw |= values
        if width is None:
            return raw
        return {v[:width].ljust(width) for v in raw}


# ── Module-level helpers ──────────────────────────────────────────────────────

# Figurative constants and their resolved literal values
_FIGURATIVE_CONSTANTS: dict[str, str] = {
    "ZERO": "0",
    "ZEROS": "0",
    "ZEROES": "0",
    "SPACE": " ",
    "SPACES": " ",
    "LOW-VALUE": "\x00",
    "LOW-VALUES": "\x00",
    "HIGH-VALUE": "\xff",
    "HIGH-VALUES": "\xff",
}


def _ancestors_upper(item: CobolDataItem) -> frozenset[str]:
    """Upper-cased names of enclosing ``CobolDataItem`` ancestors of *item*."""
    names: set[str] = set()
    node = getattr(item, "parent", None)
    while isinstance(node, CobolDataItem):
        if node.name:
            names.add(node.name.upper())
        node = getattr(node, "parent", None)
    return frozenset(names)


def _storage_children(item: CobolDataItem) -> list[CobolDataItem]:
    """*item*'s direct subordinate storage (no level-66 / 77 / 78 entries)."""
    return [
        c
        for c in item.children
        if isinstance(c, CobolDataItem) and c.level not in (66, 77, 78)
    ]


def _item_width(item: CobolDataItem) -> int | None:
    """Bytes *item* occupies, or ``None`` when its size is not known.

    An elementary item with no PICTURE (hand-built ASTs) has no knowable
    width, so its value is taken whole.
    """
    if not _storage_children(item) and item.picture_clause is None:
        return None
    return item.calculate_size() or None


def _value_text(value_clause: str, width: int | None) -> str:
    """The characters a VALUE clause puts in storage (quotes removed).

    A figurative constant fills the item (``VALUE SPACE`` is not the five
    letters ``SPACE``).
    """
    text = str(value_clause).strip()
    upper = text.upper()
    if upper in _FIGURATIVE_CONSTANTS:
        return _FIGURATIVE_CONSTANTS[upper] * (width or 1)
    return text.strip("\"'")


def _join_candidates(names: set[str]) -> str:
    """One name, or several in the analyzer's ``A/B`` convention."""
    return "/".join(sorted(names))


def _strip_quotes(value: str) -> str:
    """Remove surrounding single or double quotes from *value*.

    Returns the original string unchanged if it is not quoted.
    """
    s = value.strip()
    if len(s) >= 2 and (
        (s.startswith("'") and s.endswith("'"))
        or (s.startswith('"') and s.endswith('"'))
    ):
        return s[1:-1]
    return s


def _extract_literal(source: str) -> str | None:
    """Return the literal value for genuine literals only; ``None`` for identifiers.

    Recognises:
    * Quoted strings (single or double quotes) – the COBOL MOVE parser retains
      quotes on string literals, so ``MOVE 'X' TO Y`` yields ``source='"X"'``.
    * Figurative constants (``ZERO``, ``SPACE``, ``LOW-VALUE``, …).
    * Numeric literals (optionally signed, with optional decimal point).

    Bare identifiers (e.g. ``WS-SEG-NAME``) return ``None`` so that unresolved
    variable references are never silently recorded as segment-name candidates.
    """
    if not source:
        return None
    s = source.strip()

    # Quoted string
    if len(s) >= 2 and (
        (s.startswith("'") and s.endswith("'"))
        or (s.startswith('"') and s.endswith('"'))
    ):
        return s[1:-1]

    # Figurative constant
    upper = s.upper()
    if upper in _FIGURATIVE_CONSTANTS:
        return _FIGURATIVE_CONSTANTS[upper]

    # Numeric literal  (digits only, optional leading sign, optional decimal)
    core = s.lstrip("+-")
    if core.replace(".", "", 1).isdigit():
        return s

    # Bare identifier – value unknown
    return None
