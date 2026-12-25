"""DL/I calls and qualified SSAs checked against IMS DBDs.

:class:`~.ims_segment_analyzer.IMSSegmentAnalyzer` extracts DL/I calls and the
8-byte segment names of their SSAs from COBOL source, and
:mod:`~.ims_psb_check` joins those calls to the program's PSB. This module
joins the calls and their qualified SSAs (both COBOL working-storage SSAs
beyond byte 8 and ``EXEC DLI ... WHERE(...)`` clauses) to one or more IMS DBD
definitions (:func:`lucille.defs.api.parse_dbd`) and flags mismatches IMS will
reject at run time:

``unknown-segment``
    An SSA names a segment that does not exist in the resolved DBD (status
    ``AC``).
``invalid-hierarchy``
    A multi-SSA call names segments that do not form a valid ancestor-to-
    descendant chain in the DBD's ``SEGM PARENT=`` hierarchy (status ``AC``).
``unknown-field``
    A qualified SSA or ``EXEC DLI WHERE(...)`` clause names a search field
    that is neither a ``FIELD`` nor an ``XDFLD`` of the target segment (status
    ``AK``).
``value-length-mismatch``
    The statically known byte width of a qualification's comparison value
    (COBOL data item, literal, or ``FIELDLENGTH``) disagrees with the DBD
    ``FIELD BYTES=`` width (status ``AJ`` or misread key bytes).
``value-type-mismatch``
    The comparison value's COBOL representation or literal format disagrees
    with the DBD ``FIELD TYPE=`` (``P`` packed, ``Z`` zoned, ``H``/``F``
    binary, ``C``/``X`` character/hex).

When a :class:`~.ims_psb_check.PsbCheckReport` is supplied, each database
call's PCB maps directly to its ``DBDNAME``. Without a PSB, a single supplied
DBD is used, or multiple DBDs are matched only when the call's segments
identify one DBD uniquely; ambiguous matches, missing DBDs, and dynamic SSA
clauses are reported honestly in ``caveats`` rather than guessed.
"""

from __future__ import annotations

import re
from collections.abc import Iterator, Sequence
from dataclasses import dataclass, field
from typing import TYPE_CHECKING, Any

from ..models.ast_base import ASTNode
from ..models.data_items import CobolDataItem
from ..models.exec_statements import ExecImsStatement
from ..models.program import CobolProgram
from ..models.statements import MoveStatement
from ._names import base_data_name
from .ims_segment_analyzer import IMSDLICall, IMSSegmentAnalyzer

if TYPE_CHECKING:
    from lucille.defs.api import ImsDatabase, ImsField, ImsSegment

    from .ims_psb_check import PsbCheckReport

_SSA_SEGMENT_NAME_LEN = 8

_QUALIFIER_RE = re.compile(r"\b(?:OF|IN)\s+([A-Za-z0-9][A-Za-z0-9-]*)", re.IGNORECASE)
_PIC_REPEAT_RE = re.compile(r"\(\d+\)")
_CMD_CODE_RE = re.compile(r"^\*([A-Za-z-]+)")
_IMS_FIELD_NAME_RE = re.compile(r"^[A-Za-z0-9@#$/*-]+$")
_RELAXED_CLAUSE_RE = re.compile(
    r"^\s*([A-Za-z0-9@#$/*-]{1,8})\s*"
    r"(==|>=|<=|<>|!=|\^=|¬=|\b(?:EQ|NE|GT|GE|LT|LE)\b|=|>|<)",
    re.IGNORECASE,
)
_WHERE_CLAUSE_RE = re.compile(
    r"^\s*([A-Za-z0-9@#$/*-]{1,8})\s*"
    r"(=\s*=|>\s*=|<\s*=|<\s*>|!\s*=|\^\s*=|¬\s*=|=|>|<|\b(?:EQ|NE|GT|GE|LT|LE)\b)\s*(.+?)\s*$",
    re.IGNORECASE,
)
_ENDS_WITH_REL_OP_RE = re.compile(
    r"(?:[=<>]|\b(?:EQ|NE|GT|GE|LT|LE))$",
    re.IGNORECASE,
)
_BOOL_OPS = frozenset({"&", "*", "+", "|"})

#: Standard 2-byte IMS SSA relational operators -> normalized symbol.
_IMS_REL_OPS_2: dict[str, str] = {
    " =": "=",
    "= ": "=",
    "==": "=",
    "EQ": "EQ",
    " >": ">",
    "> ": ">",
    "GT": "GT",
    " <": "<",
    "< ": "<",
    "LT": "LT",
    ">=": ">=",
    "GE": "GE",
    "<=": "<=",
    "LE": "LE",
    "¬=": "!=",
    "^=": "!=",
    "!=": "!=",
    "NE": "NE",
}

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

_PACKED_USAGES = frozenset({"COMP_3", "COMPUTATIONAL_3", "PACKED_DECIMAL"})
_BINARY_USAGES = frozenset(
    {
        "COMP",
        "COMPUTATIONAL",
        "COMP_4",
        "COMPUTATIONAL_4",
        "COMP_5",
        "COMPUTATIONAL_5",
        "BINARY",
        "BINARY_CHAR",
        "BINARY_SHORT",
        "BINARY_LONG",
        "BINARY_DOUBLE",
    }
)
_FLOAT_USAGES = frozenset({"COMP_1", "COMPUTATIONAL_1", "COMP_2", "COMPUTATIONAL_2"})

_DBD_TYPE_NAMES: dict[str, str] = {
    "C": "character (TYPE=C)",
    "X": "hexadecimal (TYPE=X)",
    "P": "packed decimal (TYPE=P)",
    "Z": "zoned decimal (TYPE=Z)",
    "H": "halfword binary (TYPE=H)",
    "F": "fullword binary (TYPE=F)",
}


@dataclass
class SsaQualification:
    """One qualification clause extracted from an SSA or ``EXEC DLI WHERE``."""

    segment: str | None
    field: str | None
    operator: str | None
    value_source: str | None = None
    value_literal: str | None = None
    value_bytes: int | None = None
    value_kind: str | None = None
    ssa_name: str | None = None
    is_key_field: bool | None = None
    is_xdfield: bool = False
    dbd_name: str | None = None
    line: int | None = None

    def to_dict(self) -> dict[str, Any]:
        return {
            "segment": self.segment,
            "field": self.field,
            "operator": self.operator,
            "value_source": self.value_source,
            "value_literal": self.value_literal,
            "value_bytes": self.value_bytes,
            "value_kind": self.value_kind,
            "ssa_name": self.ssa_name,
            "is_key_field": self.is_key_field,
            "is_xdfield": self.is_xdfield,
            "dbd_name": self.dbd_name,
            "location": {"line": self.line} if self.line is not None else None,
        }


@dataclass
class DbdFinding:
    """One DL/I call or SSA qualification defect found against IMS DBDs."""

    kind: str
    severity: str
    message: str
    function_code: str | None
    pcb_name: str | None
    dbd_name: str | None
    segment: str | None
    field: str | None = None
    ssa_name: str | None = None
    line: int | None = None

    def to_dict(self) -> dict[str, Any]:
        return {
            "kind": self.kind,
            "severity": self.severity,
            "message": self.message,
            "function_code": self.function_code,
            "pcb_name": self.pcb_name,
            "dbd_name": self.dbd_name,
            "segment": self.segment,
            "field": self.field,
            "ssa_name": self.ssa_name,
            "location": {"line": self.line} if self.line is not None else None,
        }


@dataclass
class DbdCheckReport:
    """A program's DL/I calls and qualified SSAs checked against IMS DBDs."""

    dbds: list[str] = field(default_factory=list)
    qualifications: list[SsaQualification] = field(default_factory=list)
    findings: list[DbdFinding] = field(default_factory=list)
    caveats: list[str] = field(default_factory=list)

    def to_dict(self) -> dict[str, Any]:
        return {
            "dbds": list(self.dbds),
            "qualification_count": len(self.qualifications),
            "qualifications": [q.to_dict() for q in self.qualifications],
            "finding_count": len(self.findings),
            "findings": [f.to_dict() for f in self.findings],
            "caveats": list(self.caveats),
        }


@dataclass(frozen=True)
class _TailChunk:
    """One storage leaf (or slice of one) past byte 8 of a COBOL SSA."""

    text: str | None
    width: int | None
    item: CobolDataItem
    is_partial: bool = False


class _DataResolver:
    """Collect DATA DIVISION items and MOVE literals for SSA inspection."""

    def __init__(self, ast: CobolProgram) -> None:
        self.items: dict[str, CobolDataItem] = {}
        self.moved: dict[str, set[str]] = {}
        self.qualified_moves: dict[str, list[tuple[frozenset[str], set[str]]]] = {}
        self._collect_items(ast)
        self._collect_moves(ast)

    def _collect_items(self, node: ASTNode) -> None:
        if isinstance(node, CobolDataItem) and node.name:
            self.items[node.name.upper()] = node
        for child in node.children:
            self._collect_items(child)

    def _collect_moves(self, node: ASTNode) -> None:
        if isinstance(node, MoveStatement) and node.source and node.targets:
            literal = _extract_literal(node.source)
            if literal is not None:
                for target in node.targets:
                    self._record_move(target, literal)
        for child in node.children:
            self._collect_moves(child)

    def _record_move(self, target: str, literal: str) -> None:
        qualifiers = frozenset(q.upper() for q in _QUALIFIER_RE.findall(target))
        if qualifiers:
            base = base_data_name(target).upper()
            self.qualified_moves.setdefault(base, []).append((qualifiers, {literal}))
        else:
            self.moved.setdefault(target.upper(), set()).add(literal)

    def leaf_values(
        self, leaf: CobolDataItem, scope: frozenset[str], width: int | None
    ) -> set[str]:
        raw: set[str] = set()
        if leaf.value_clause is not None:
            raw.add(_value_text(leaf.value_clause, width))
        if not leaf.is_filler and leaf.name:
            name = leaf.name.upper()
            raw |= self.moved.get(name, set())
            for qualifiers, values in self.qualified_moves.get(name, []):
                if qualifiers <= scope:
                    raw |= values
        if width is None:
            return raw
        return {v[:width].ljust(width) for v in raw}

    def single_static_text(
        self, leaf: CobolDataItem, scope: frozenset[str], width: int | None
    ) -> str | None:
        values = self.leaf_values(leaf, scope, width)
        return next(iter(values)) if len(values) == 1 else None

    def ssa_leaves(
        self, group: CobolDataItem, scope: frozenset[str]
    ) -> Iterator[tuple[CobolDataItem, frozenset[str]]]:
        for child in _storage_children(group):
            if child.redefines:
                continue
            if _storage_children(child) and not self.leaf_values(child, scope, None):
                inner = scope | {(child.name or "").upper()}
                yield from self.ssa_leaves(child, inner)
            else:
                yield child, scope

    def tail_chunks(self, ssa_var: str) -> tuple[list[_TailChunk], bool]:
        """Return ``(chunks_after_byte_8, is_dynamic_whole_ssa)``."""
        item = self.items.get(ssa_var.upper())
        if item is None:
            return [], False
        if _storage_children(item):
            return self._group_tail_chunks(item, ssa_var.upper()), False
        return self._elementary_tail_chunks(item, ssa_var.upper())

    def _group_tail_chunks(
        self, group: CobolDataItem, ssa_upper: str
    ) -> list[_TailChunk]:
        chunks: list[_TailChunk] = []
        offset = 0
        for leaf, scope in self.ssa_leaves(group, frozenset({ssa_upper})):
            width = _item_width(leaf)
            text = self.single_static_text(leaf, scope, width)
            if width is None:
                break
            leaf_end = offset + width
            if leaf_end > _SSA_SEGMENT_NAME_LEN:
                if offset < _SSA_SEGMENT_NAME_LEN:
                    skip = _SSA_SEGMENT_NAME_LEN - offset
                    sub = text[skip:] if text is not None else None
                    chunks.append(_TailChunk(sub, width - skip, leaf, True))
                else:
                    chunks.append(_TailChunk(text, width, leaf, False))
            offset = leaf_end
        return chunks

    def _elementary_tail_chunks(
        self, item: CobolDataItem, ssa_upper: str
    ) -> tuple[list[_TailChunk], bool]:
        width = _item_width(item)
        values = self.leaf_values(item, frozenset({ssa_upper}), width)
        if len(values) == 1:
            text = next(iter(values))
            if len(text) > _SSA_SEGMENT_NAME_LEN:
                tail = text[_SSA_SEGMENT_NAME_LEN:]
                return [_TailChunk(tail, len(tail), item, True)], False
            return [], False
        has_qual = any("(" in v[_SSA_SEGMENT_NAME_LEN:] for v in values)
        return [], has_qual


class _ChunkCursor:
    """Character-and-chunk cursor over an SSA's tail beyond byte 8."""

    def __init__(self, chunks: list[_TailChunk]) -> None:
        self.chunks = chunks
        self.idx = 0
        self.pos = 0

    def eof(self) -> bool:
        return self.idx >= len(self.chunks)

    def peek_static_run(self) -> str:
        """All contiguous static text from the current position onward."""
        parts: list[str] = []
        i, p = self.idx, self.pos
        while i < len(self.chunks) and self.chunks[i].text is not None:
            text = self.chunks[i].text or ""
            parts.append(text[p:])
            i += 1
            p = 0
        return "".join(parts)

    def advance_chars(self, count: int) -> None:
        remaining = count
        while remaining > 0 and self.idx < len(self.chunks):
            text = self.chunks[self.idx].text or ""
            avail = len(text) - self.pos
            if remaining < avail:
                self.pos += remaining
                return
            remaining -= avail
            self.idx += 1
            self.pos = 0

    def at_chunk_start(self) -> bool:
        return self.pos == 0 and self.idx < len(self.chunks)


def check_against_dbds(
    ast: CobolProgram,
    dbds: Sequence[ImsDatabase] | ImsDatabase,
    *,
    psb_report: PsbCheckReport | None = None,
    calls: list[IMSDLICall] | None = None,
) -> DbdCheckReport:
    """Validate *ast*'s DL/I calls and qualified SSAs against *dbds*."""
    dbd_list = list(dbds) if isinstance(dbds, Sequence) else [dbds]
    report = DbdCheckReport()
    if not dbd_list:
        report.caveats.append(
            "no IMS DBD definitions supplied; DL/I segments and SSA "
            "qualifications were not checked against a DBD"
        )
        return report

    dbd_map = _index_dbds(dbd_list, report)
    unique_dbds = list(dbd_map.values())
    if calls is None:
        calls = IMSSegmentAnalyzer().analyze(ast)

    resolver = _DataResolver(ast)
    exec_stmts = _exec_dli_by_location(ast)
    missing_dbds: set[str] = set()
    unresolved_segments = 0

    for idx, call in enumerate(calls):
        if not call.segment_names:
            continue
        dbd, no_match_all = _resolve_call_dbd(
            call, idx, unique_dbds, dbd_map, psb_report, missing_dbds, report.caveats
        )
        if dbd is None:
            if no_match_all:
                _report_unknown_across_dbds(report, call, unique_dbds)
            continue

        unresolved_segments += sum(1 for s in call.segment_names if s is None)
        _validate_call_segments(report, call, dbd)
        quals, qual_caveats = _extract_call_qualifications(resolver, exec_stmts, call)
        for caveat in qual_caveats:
            _add_caveat(report.caveats, caveat)
        for qual in quals:
            _validate_qualification(report, call, dbd, qual)
            report.qualifications.append(qual)

    if missing_dbds:
        names = ", ".join(sorted(missing_dbds))
        _add_caveat(
            report.caveats,
            f"PSB references DBD(s) {names} not supplied via --dbd; calls "
            "through those PCBs were not checked against a DBD",
        )
    if unresolved_segments:
        _add_caveat(
            report.caveats,
            f"{unresolved_segments} SSA segment name(s) could not be resolved "
            "statically; not checked against a DBD",
        )
    return report


def _index_dbds(
    dbd_list: list[ImsDatabase], report: DbdCheckReport
) -> dict[str, ImsDatabase]:
    dbd_map: dict[str, ImsDatabase] = {}
    duplicates: list[str] = []
    for dbd in dbd_list:
        key = dbd.name.upper()
        if key in dbd_map:
            duplicates.append(key)
            continue
        dbd_map[key] = dbd
        report.dbds.append(key)
    if duplicates:
        names = ", ".join(sorted(set(duplicates)))
        _add_caveat(
            report.caveats,
            f"duplicate DBD definition(s) supplied for {names}; using the first",
        )
    return dbd_map


def _exec_dli_by_location(
    ast: CobolProgram,
) -> dict[tuple[int, int], list[ExecImsStatement]]:
    by_loc: dict[tuple[int, int], list[ExecImsStatement]] = {}
    for stmt in ast.find_all_by_type("ExecImsStatement"):
        if not isinstance(stmt, ExecImsStatement):
            continue
        loc = stmt.location
        key = (loc.line, loc.column) if loc is not None else (0, 0)
        by_loc.setdefault(key, []).append(stmt)
    return by_loc


def _single_psb_dbd(
    psb_report: PsbCheckReport, dbd_map: dict[str, ImsDatabase]
) -> ImsDatabase | None:
    """Return the sole DB DBD referenced by *psb_report* when uniquely known."""
    if psb_report.io_pcb_passed is None:
        return None
    db_names = {
        pcb.dbdname.upper()
        for pcb in psb_report.pcb_parameters.values()
        if not isinstance(pcb, str) and pcb.type.upper() == "DB" and pcb.dbdname
    }
    if len(db_names) == 1:
        return dbd_map.get(next(iter(db_names)))
    return None


def _resolve_call_dbd(
    call: IMSDLICall,
    idx: int,
    dbd_list: list[ImsDatabase],
    dbd_map: dict[str, ImsDatabase],
    psb_report: PsbCheckReport | None,
    missing_dbds: set[str],
    caveats: list[str],
) -> tuple[ImsDatabase | None, bool]:
    """Return ``(resolved_dbd, report_unknown_across_all)``."""
    pcb_info = (
        psb_report.call_pcbs[idx]
        if psb_report is not None and idx < len(psb_report.call_pcbs)
        else None
    )
    if pcb_info is not None:
        if str(pcb_info.get("type") or "").upper() != "DB":
            return None, False
        dbdname = str(pcb_info.get("dbdname") or "").upper()
        if dbdname in dbd_map:
            return dbd_map[dbdname], False
        if dbdname:
            missing_dbds.add(dbdname)
        return None, False

    if psb_report is not None:
        sole_dbd = _single_psb_dbd(psb_report, dbd_map)
        if sole_dbd is not None:
            return sole_dbd, False
        _add_caveat(
            caveats,
            f"{_where(call)}: --psb was supplied but this call's PCB could not "
            "be mapped to a DBD; not checked against a DBD",
        )
        return None, False

    if len(dbd_list) == 1:
        return dbd_list[0], False

    return _match_dbd_without_psb(call, dbd_list, caveats)


def _match_dbd_without_psb(
    call: IMSDLICall,
    dbd_list: list[ImsDatabase],
    caveats: list[str],
) -> tuple[ImsDatabase | None, bool]:
    """Pick the unique DBD matching *call*'s segments, or emit a caveat."""
    resolved = _flat_segment_names(call.segment_names)
    if not resolved:
        _add_caveat(
            caveats,
            f"{_where(call)}: multiple DBDs supplied without --psb and no "
            "segment name could be resolved statically; not checked against a DBD",
        )
        return None, False

    full = [d for d in dbd_list if all(d.segment(s) is not None for s in resolved)]
    if len(full) == 1:
        return full[0], False
    if len(full) > 1:
        _ambiguous_dbd_caveat(call, full, resolved, caveats)
        return None, False

    partial = [d for d in dbd_list if any(d.segment(s) is not None for s in resolved)]
    if len(partial) == 1:
        return partial[0], False
    if len(partial) > 1:
        _ambiguous_dbd_caveat(call, partial, resolved, caveats)
        return None, False
    return None, True


def _ambiguous_dbd_caveat(
    call: IMSDLICall,
    matches: list[ImsDatabase],
    resolved: list[str],
    caveats: list[str],
) -> None:
    names = ", ".join(d.name for d in matches)
    segs = ", ".join(resolved)
    _add_caveat(
        caveats,
        f"{_where(call)}: segment(s) {segs} match multiple supplied DBDs "
        f"({names}) without --psb; not checked against a DBD",
    )


def _report_unknown_across_dbds(
    report: DbdCheckReport, call: IMSDLICall, dbd_list: list[ImsDatabase]
) -> None:
    dbd_names = ", ".join(d.name for d in dbd_list)
    line = _line(call)
    for idx, seg in enumerate(call.segment_names):
        if seg is None:
            continue
        ssa_name = call.ssa_names[idx] if idx < len(call.ssa_names) else None
        for candidate in seg.split("/"):
            report.findings.append(
                DbdFinding(
                    kind="unknown-segment",
                    severity="error",
                    message=(
                        f"{call.function_code or 'DL/I call'} names segment "
                        f"{candidate}, which is not defined in any supplied DBD "
                        f"({dbd_names}); IMS returns status AC"
                    ),
                    function_code=call.function_code,
                    pcb_name=call.pcb_name,
                    dbd_name=None,
                    segment=candidate,
                    ssa_name=ssa_name,
                    line=line,
                )
            )


def _validate_call_segments(
    report: DbdCheckReport, call: IMSDLICall, dbd: ImsDatabase
) -> None:
    """Validate segment existence and multi-SSA hierarchy path against *dbd*."""
    line = _line(call)
    known_path: list[str] = []
    has_ambiguous = False

    for idx, raw_seg in enumerate(call.segment_names):
        if raw_seg is None:
            continue
        ssa_name = call.ssa_names[idx] if idx < len(call.ssa_names) else None
        if "/" in raw_seg:
            has_ambiguous = True
            _check_multi_candidate_segment(report, call, dbd, raw_seg, ssa_name, line)
            continue
        seg = raw_seg.upper()
        if dbd.segment(seg) is None:
            report.findings.append(
                DbdFinding(
                    kind="unknown-segment",
                    severity="error",
                    message=(
                        f"{call.function_code or 'DL/I call'} names segment "
                        f"{seg}, which is not defined in DBD {dbd.name}; "
                        "IMS returns status AC"
                    ),
                    function_code=call.function_code,
                    pcb_name=call.pcb_name,
                    dbd_name=dbd.name,
                    segment=seg,
                    ssa_name=ssa_name,
                    line=line,
                )
            )
            continue
        known_path.append(seg)

    if has_ambiguous and len(call.segment_names) > 1:
        _add_caveat(
            report.caveats,
            f"{_where(call)}: multi-SSA call has a dynamically varying segment "
            "name; full hierarchy path was not checked",
        )
        return

    _validate_hierarchy_path(report, call, dbd, known_path, line)


def _check_multi_candidate_segment(
    report: DbdCheckReport,
    call: IMSDLICall,
    dbd: ImsDatabase,
    raw_seg: str,
    ssa_name: str | None,
    line: int | None,
) -> None:
    for candidate in raw_seg.split("/"):
        seg = candidate.upper()
        if dbd.segment(seg) is None:
            report.findings.append(
                DbdFinding(
                    kind="unknown-segment",
                    severity="error",
                    message=(
                        f"{call.function_code or 'DL/I call'} can name segment "
                        f"{seg} (from {raw_seg}), which is not defined in DBD "
                        f"{dbd.name}; IMS returns status AC"
                    ),
                    function_code=call.function_code,
                    pcb_name=call.pcb_name,
                    dbd_name=dbd.name,
                    segment=seg,
                    ssa_name=ssa_name,
                    line=line,
                )
            )


def _validate_hierarchy_path(
    report: DbdCheckReport,
    call: IMSDLICall,
    dbd: ImsDatabase,
    known_path: list[str],
    line: int | None,
) -> None:
    """Every successive SSA segment must descend from the previous one."""
    for prev_seg, curr_seg in zip(known_path, known_path[1:], strict=False):
        ancestors = [s.name for s in dbd.path(curr_seg)[:-1]]
        if prev_seg not in ancestors:
            expected = " -> ".join(s.name for s in dbd.path(curr_seg))
            report.findings.append(
                DbdFinding(
                    kind="invalid-hierarchy",
                    severity="error",
                    message=(
                        f"{call.function_code or 'DL/I call'} places segment "
                        f"{curr_seg} after {prev_seg}, which is not an ancestor "
                        f"in DBD {dbd.name} (expected path: {expected}); "
                        "IMS returns status AC"
                    ),
                    function_code=call.function_code,
                    pcb_name=call.pcb_name,
                    dbd_name=dbd.name,
                    segment=curr_seg,
                    line=line,
                )
            )


def _extract_call_qualifications(
    resolver: _DataResolver,
    exec_stmts: dict[tuple[int, int], list[ExecImsStatement]],
    call: IMSDLICall,
) -> tuple[list[SsaQualification], list[str]]:
    if call.interface == "EXEC DLI":
        loc = call.location
        key = (loc.line, loc.column) if loc is not None else (0, 0)
        bucket = exec_stmts.get(key)
        stmt = bucket.pop(0) if bucket else None
        if stmt is None:
            return [], []
        return _extract_exec_dli_qualifications(resolver, stmt, call)

    quals: list[SsaQualification] = []
    caveats: list[str] = []
    line = _line(call)
    for idx, ssa_name in enumerate(call.ssa_names):
        seg = call.segment_names[idx] if idx < len(call.segment_names) else None
        if seg is None:
            continue
        if "/" in seg:
            caveats.append(
                f"{_where(call)}: SSA {ssa_name} has multiple candidate segment "
                f"names ({seg}); its qualification clauses were not checked"
            )
            continue
        ssa_quals, ssa_caveats = _extract_ssa_qualifications(
            resolver, ssa_name, seg.upper(), line
        )
        quals.extend(ssa_quals)
        caveats.extend(ssa_caveats)
    return quals, caveats


def _extract_ssa_qualifications(
    resolver: _DataResolver,
    ssa_name: str,
    segment: str,
    line: int | None,
) -> tuple[list[SsaQualification], list[str]]:
    chunks, is_dynamic_whole = resolver.tail_chunks(ssa_name)
    where = f"line {line}" if line is not None else "a call"
    if is_dynamic_whole:
        return [], [
            f"{where}: SSA {ssa_name} has multiple runtime values containing "
            "qualifications; qualification clauses were not checked"
        ]
    if not chunks:
        return [], []

    cursor = _ChunkCursor(chunks)
    status = _consume_ssa_prefix(cursor)
    if status == "unqualified":
        return [], []
    if status == "dynamic":
        return [], [
            f"{where}: SSA {ssa_name} has dynamic bytes beyond the 8-byte "
            "segment name; qualification clauses were not checked"
        ]

    return _parse_ssa_clauses(cursor, ssa_name, segment, line)


def _consume_ssa_prefix(cursor: _ChunkCursor) -> str:
    """Consume optional command codes and opening ``(`` past byte 8.

    Returns ``"qualified"``, ``"unqualified"``, or ``"dynamic"``.
    """
    prefix = cursor.peek_static_run()
    if not prefix:
        return "dynamic"
    if prefix[0] == " ":
        return "unqualified"
    if prefix[0] == "*":
        match = _CMD_CODE_RE.match(prefix)
        if not match:
            return "dynamic"
        cursor.advance_chars(match.end())
        prefix = cursor.peek_static_run()
        if not prefix:
            return "unqualified" if cursor.eof() else "dynamic"
        if prefix[0] == " ":
            return "unqualified"
    if prefix[0] == "(":
        cursor.advance_chars(1)
        return "qualified"
    return "dynamic"


def _parse_ssa_clauses(
    cursor: _ChunkCursor,
    ssa_name: str,
    segment: str,
    line: int | None,
) -> tuple[list[SsaQualification], list[str]]:
    quals: list[SsaQualification] = []
    caveats: list[str] = []
    where = f"line {line}" if line is not None else "a call"

    while not cursor.eof():
        head = cursor.peek_static_run()
        if head.startswith(")"):
            break
        if head.startswith("("):
            cursor.advance_chars(1)
            continue

        parsed_head = _parse_ssa_field_and_op(head)
        if parsed_head is None:
            caveats.append(
                f"{where}: SSA {ssa_name} qualification clause could not be "
                "resolved statically"
            )
            break
        field_name, operator, consumed = parsed_head
        cursor.advance_chars(consumed)

        val_source, val_literal, val_bytes, val_kind, ok = _consume_ssa_value(cursor)
        quals.append(
            SsaQualification(
                segment=segment,
                field=field_name,
                operator=operator,
                value_source=val_source,
                value_literal=val_literal,
                value_bytes=val_bytes,
                value_kind=val_kind,
                ssa_name=ssa_name,
                line=line,
            )
        )
        if not ok:
            caveats.append(
                f"{where}: SSA {ssa_name} comparison value for field "
                f"{field_name} could not be sized statically"
            )
            break

        delim = cursor.peek_static_run()
        if not delim:
            break
        while delim.startswith(")"):
            cursor.advance_chars(1)
            delim = cursor.peek_static_run()
        if delim and delim[0] in _BOOL_OPS:
            cursor.advance_chars(1)
            continue
        break

    return quals, caveats


def _parse_ssa_field_and_op(head: str) -> tuple[str, str, int] | None:
    """Parse ``<field><op>`` at the start of *head*; return ``(field, op, chars)``."""
    if not head:
        return None
    if len(head) >= 10:
        raw_field = head[:8]
        raw_op = head[8:10]
        stripped_field = raw_field.strip()
        op = _IMS_REL_OPS_2.get(raw_op.upper())
        if (
            stripped_field
            and _IMS_FIELD_NAME_RE.match(stripped_field)
            and op is not None
        ):
            return stripped_field.upper(), op, 10

    match = _RELAXED_CLAUSE_RE.match(head)
    if match:
        return match.group(1).upper(), _normalize_op(match.group(2)), match.end()
    return None


def _consume_ssa_value(
    cursor: _ChunkCursor,
) -> tuple[str | None, str | None, int | None, str | None, bool]:
    """Read the comparison value following an SSA relational operator.

    Returns ``(source, literal, byte_width, kind, resolved)``.
    """
    if cursor.eof():
        return None, None, None, None, False
    if cursor.at_chunk_start() and not cursor.chunks[cursor.idx].is_partial:
        return _consume_leaf_value_chunks(cursor)
    return _consume_inline_literal_value(cursor)


def _consume_leaf_value_chunks(
    cursor: _ChunkCursor,
) -> tuple[str | None, str | None, int | None, str | None, bool]:
    """Read one or more dedicated COBOL leaf chunks holding the SSA value."""
    collected: list[_TailChunk] = []
    while not cursor.eof():
        chunk = cursor.chunks[cursor.idx]
        if chunk.text is not None and _is_delimiter_chunk(chunk.text):
            break
        if chunk.text is not None and (")" in chunk.text):
            if not collected:
                return _consume_inline_literal_value(cursor)
            idx = chunk.text.index(")")
            if idx > 0:
                collected.append(_TailChunk(chunk.text[:idx], idx, chunk.item, True))
                cursor.advance_chars(idx)
            break
        collected.append(chunk)
        cursor.idx += 1
        cursor.pos = 0

    if not collected:
        return None, None, None, None, False
    if len(collected) == 1:
        chunk = collected[0]
        item = chunk.item
        source = None if item.is_filler else item.name
        literal = chunk.text if chunk.text is not None else None
        return (
            source,
            literal,
            chunk.width,
            _classify_cobol_item(item),
            chunk.width is not None,
        )

    widths = [c.width for c in collected]
    total_width = (
        sum(w for w in widths if w is not None)
        if all(w is not None for w in widths)
        else None
    )
    kinds = {_classify_cobol_item(c.item) for c in collected}
    kind = "zoned" if kinds == {"zoned"} else "alphanumeric"
    names = [c.item.name for c in collected if not c.item.is_filler and c.item.name]
    source = "+".join(names) if names else None
    literal = (
        "".join(c.text for c in collected if c.text is not None)
        if all(c.text is not None for c in collected)
        else None
    )
    return source, literal, total_width, kind, total_width is not None


def _is_delimiter_chunk(text: str) -> bool:
    return bool(text) and (text[0] == ")" or text[0] in _BOOL_OPS)


def _consume_inline_literal_value(
    cursor: _ChunkCursor,
) -> tuple[str | None, str | None, int | None, str | None, bool]:
    """Read an inline static literal value up to ``)`` or a boolean connector."""
    text = cursor.peek_static_run()
    end = _find_inline_value_end(text)
    if end is None:
        return None, None, None, None, False
    literal = text[:end]
    cursor.advance_chars(end)
    return None, literal, len(literal), "literal", True


def _find_inline_value_end(text: str) -> int | None:
    """Index of the closing ``)`` or next boolean clause separator in *text*."""
    for i, ch in enumerate(text):
        if ch == ")":
            return i
        if ch in _BOOL_OPS and _parse_ssa_field_and_op(text[i + 1 :]) is not None:
            return i
    return None


def _extract_exec_dli_qualifications(
    resolver: _DataResolver,
    stmt: ExecImsStatement,
    call: IMSDLICall,
) -> tuple[list[SsaQualification], list[str]]:
    quals: list[SsaQualification] = []
    caveats: list[str] = []
    line = _line(call)
    where = _where(call)
    seg_idx = -1
    current_seg: str | None = None
    last_where_quals: list[SsaQualification] = []

    for argument in stmt.arguments:
        keyword, _, rest = argument.partition("(")
        keyword = keyword.strip().upper()
        inner = rest[:-1].strip() if rest.endswith(")") else rest.strip()
        if keyword == "SEGMENT":
            seg_idx += 1
            raw = (
                call.segment_names[seg_idx]
                if seg_idx < len(call.segment_names)
                else None
            )
            current_seg = raw.upper() if raw and "/" not in raw else None
            last_where_quals = []
        elif keyword == "WHERE" and inner:
            if current_seg is None:
                caveats.append(
                    f"{where}: EXEC DLI WHERE({inner}) applies to an unresolved "
                    "segment; not checked against a DBD"
                )
                last_where_quals = []
                continue
            parsed = _parse_where_clauses(
                resolver, inner, current_seg, line, where, caveats
            )
            quals.extend(parsed)
            last_where_quals = parsed
        elif keyword == "FIELDLENGTH" and inner and last_where_quals:
            _apply_fieldlengths(last_where_quals, inner)

    return quals, caveats


def _parse_where_clauses(
    resolver: _DataResolver,
    where_text: str,
    segment: str,
    line: int | None,
    where_loc: str,
    caveats: list[str],
) -> list[SsaQualification]:
    quals: list[SsaQualification] = []
    for raw_clause in _split_where_clauses(where_text):
        cleaned = _strip_outer_parens(raw_clause)
        match = _WHERE_CLAUSE_RE.match(cleaned)
        if not match:
            caveats.append(
                f"{where_loc}: EXEC DLI WHERE clause {cleaned!r} could not be "
                "parsed statically"
            )
            continue
        field_name = match.group(1).upper()
        operator = _normalize_op(match.group(2))
        rhs = match.group(3).strip()
        val_source, val_literal, val_bytes, val_kind = _resolve_where_rhs(
            resolver, rhs, where_loc, field_name, caveats
        )
        quals.append(
            SsaQualification(
                segment=segment,
                field=field_name,
                operator=operator,
                value_source=val_source,
                value_literal=val_literal,
                value_bytes=val_bytes,
                value_kind=val_kind,
                ssa_name=None,
                line=line,
            )
        )
    return quals


def _where_keyword_len(text: str, pos: int) -> int:
    """Return length of ``AND``/``OR`` connector at *pos*, or 0 if not a connector."""
    if pos == 0 or not (text[pos - 1].isspace() or text[pos - 1] == ")"):
        return 0
    upper_rest = text[pos : pos + 4].upper()
    for kw in ("AND", "OR"):
        end = pos + len(kw)
        if upper_rest.startswith(kw) and (
            end < len(text) and (text[end].isspace() or text[end] == "(")
        ):
            return len(kw)
    return 0


def _is_unary_plus(buf: list[str]) -> bool:
    """True when a ``+`` immediately follows a relational operator."""
    prefix = "".join(buf).rstrip()
    return bool(prefix and _ENDS_WITH_REL_OP_RE.search(prefix))


def _split_where_clauses(text: str) -> list[str]:
    """Split a WHERE expression on unquoted AND / OR / & / | / * / + connectors."""
    parts: list[str] = []
    buf: list[str] = []
    quote: str | None = None
    i = 0
    n = len(text)

    while i < n:
        ch = text[i]
        if quote is not None:
            buf.append(ch)
            if ch == quote:
                if i + 1 < n and text[i + 1] == quote:
                    buf.append(text[i + 1])
                    i += 2
                    continue
                quote = None
            i += 1
            continue
        if ch in "'\"":
            quote = ch
            buf.append(ch)
            i += 1
            continue
        if ch in _BOOL_OPS and not (ch == "+" and _is_unary_plus(buf)):
            part = "".join(buf).strip()
            if part:
                parts.append(part)
            buf = []
            i += 1
            continue
        kw_len = _where_keyword_len(text, i)
        if kw_len:
            part = "".join(buf).strip()
            if part:
                parts.append(part)
            buf = []
            i += kw_len
            continue
        buf.append(ch)
        i += 1

    tail = "".join(buf).strip()
    if tail:
        parts.append(tail)
    return parts


def _strip_outer_parens(text: str) -> str:
    s = text.strip()
    while s.startswith("(") and s.endswith(")"):
        s = s[1:-1].strip()
    return s


def _resolve_where_rhs(
    resolver: _DataResolver,
    rhs: str,
    where_loc: str,
    field_name: str,
    caveats: list[str],
) -> tuple[str | None, str | None, int | None, str | None]:
    stripped = rhs.lstrip(":").strip()
    item = resolver.items.get(stripped.upper())
    if item is not None:
        width = _item_width(item)
        literal = resolver.single_static_text(item, frozenset(), width)
        return item.name, literal, width, _classify_cobol_item(item)

    if len(stripped) >= 2 and stripped[0] in "'\"" and stripped[-1] == stripped[0]:
        inner = stripped[1:-1]
        return None, inner, len(inner), "literal"

    if stripped[:1] in "+-":
        core = stripped[1:].strip()
        if core.isdigit():
            return None, f"{stripped[0]}{core}", len(core), "literal"
    elif stripped.isdigit():
        return None, stripped, len(stripped), "literal"

    caveats.append(
        f"{where_loc}: EXEC DLI WHERE comparison operand {rhs!r} for field "
        f"{field_name} is not a declared COBOL data item or literal; "
        "value length and type were not checked"
    )
    return stripped, None, None, None


def _apply_fieldlengths(quals: list[SsaQualification], text: str) -> None:
    parts = [p.strip() for p in re.split(r"[,\s]+", text) if p.strip()]
    for qual, token in zip(quals, parts, strict=False):
        if token.isdigit():
            qual.value_bytes = int(token)


def _validate_qualification(
    report: DbdCheckReport,
    call: IMSDLICall,
    dbd: ImsDatabase,
    qual: SsaQualification,
) -> None:
    qual.dbd_name = dbd.name
    if not qual.segment or not qual.field:
        return
    segment = dbd.segment(qual.segment)
    if segment is None:
        return

    dbd_field = segment.find_field(qual.field)
    if dbd_field is not None:
        qual.is_key_field = bool(dbd_field.sequence)
        qual.is_xdfield = False
        _check_field_value(
            report, call, dbd, segment, qual, dbd_field.bytes, dbd_field.type
        )
        return

    xd = _find_xdfield(segment, qual.field)
    if xd is not None:
        qual.is_key_field = False
        qual.is_xdfield = True
        exp_bytes, exp_type = _xdfield_spec(dbd, segment, xd)
        _check_field_value(report, call, dbd, segment, qual, exp_bytes, exp_type)
        return

    qual.is_key_field = None
    report.findings.append(
        DbdFinding(
            kind="unknown-field",
            severity="error",
            message=(
                f"{call.function_code or 'DL/I call'} qualifies segment "
                f"{segment.name} on field {qual.field}, which is not a FIELD or "
                f"XDFLD of {segment.name} in DBD {dbd.name}; IMS returns status AK"
            ),
            function_code=call.function_code,
            pcb_name=call.pcb_name,
            dbd_name=dbd.name,
            segment=segment.name,
            field=qual.field,
            ssa_name=qual.ssa_name,
            line=qual.line,
        )
    )


def _find_xdfield(segment: ImsSegment, field_name: str) -> dict[str, Any] | None:
    wanted = field_name.upper()
    for xd in segment.xdfields:
        if str(xd.get("name") or "").upper() == wanted:
            return xd
    return None


def _xdfield_spec(
    dbd: ImsDatabase, segment: ImsSegment, xd: dict[str, Any]
) -> tuple[int | None, str | None]:
    """Expected ``(bytes, type)`` for a secondary-index XDFLD when derivable."""
    search_names: list[str] = list(xd.get("search_fields") or [])
    if not search_names or xd.get("subsequence_fields"):
        return None, None
    source_seg = dbd.segment(str(xd["segment"])) if xd.get("segment") else segment
    if source_seg is None:
        return None, None
    fields: list[ImsField] = []
    for name in search_names:
        found = source_seg.find_field(name)
        if found is None or found.bytes is None:
            return None, None
        fields.append(found)
    total_bytes = sum(f.bytes for f in fields if f.bytes is not None)
    field_type = fields[0].type if len(fields) == 1 else None
    return total_bytes, field_type


def _check_field_value(
    report: DbdCheckReport,
    call: IMSDLICall,
    dbd: ImsDatabase,
    segment: ImsSegment,
    qual: SsaQualification,
    expected_bytes: int | None,
    expected_type: str | None,
) -> None:
    if (
        expected_bytes is not None
        and qual.value_bytes is not None
        and qual.value_bytes != expected_bytes
    ):
        report.findings.append(
            DbdFinding(
                kind="value-length-mismatch",
                severity="error",
                message=(
                    f"{call.function_code or 'DL/I call'} qualifies "
                    f"{segment.name}.{qual.field} with {qual.value_bytes} byte(s), "
                    f"but DBD {dbd.name} defines {qual.field} as BYTES={expected_bytes}"
                ),
                function_code=call.function_code,
                pcb_name=call.pcb_name,
                dbd_name=dbd.name,
                segment=segment.name,
                field=qual.field,
                ssa_name=qual.ssa_name,
                line=qual.line,
            )
        )

    mismatch = _check_value_type(expected_type, qual)
    if mismatch is not None:
        severity, reason = mismatch
        report.findings.append(
            DbdFinding(
                kind="value-type-mismatch",
                severity=severity,
                message=(
                    f"{call.function_code or 'DL/I call'} qualifies "
                    f"{segment.name}.{qual.field} ({reason}) in DBD {dbd.name}"
                ),
                function_code=call.function_code,
                pcb_name=call.pcb_name,
                dbd_name=dbd.name,
                segment=segment.name,
                field=qual.field,
                ssa_name=qual.ssa_name,
                line=qual.line,
            )
        )


def _check_value_type(
    expected_type: str | None, qual: SsaQualification
) -> tuple[str, str] | None:
    """Return ``(severity, reason)`` if *qual*'s value type conflicts with DBD."""
    if not expected_type or not qual.value_kind:
        return None
    dbd_type = expected_type.upper()
    kind = qual.value_kind
    desc = _DBD_TYPE_NAMES.get(dbd_type, f"TYPE={dbd_type}")

    if dbd_type == "P":
        if kind == "packed":
            return None
        sev = "warning" if kind == "alphanumeric" else "error"
        return sev, f"DBD defines {desc}, but comparison value is {kind}"

    if dbd_type == "Z":
        return _check_zoned_type(kind, qual.value_literal, desc)

    if dbd_type in ("H", "F"):
        if kind == "binary":
            return None
        sev = "warning" if kind == "alphanumeric" else "error"
        return sev, f"DBD defines {desc}, but comparison value is {kind}"

    if dbd_type in ("C", "X") and kind in ("packed", "binary", "float"):
        return "warning", f"DBD defines {desc}, but comparison value is {kind}"

    return None


def _check_zoned_type(
    kind: str, literal: str | None, desc: str
) -> tuple[str, str] | None:
    if kind == "zoned":
        return None
    if kind == "literal":
        if literal is not None and _is_digits(literal):
            return None
        return (
            "error",
            f"DBD defines {desc}, but comparison literal {literal!r} is non-numeric",
        )
    if kind == "alphanumeric":
        if literal is not None and _is_digits(literal):
            return None
        sev = "error" if literal is not None else "warning"
        return sev, f"DBD defines {desc}, but comparison value is alphanumeric"
    return "error", f"DBD defines {desc}, but comparison value is {kind}"


def _classify_cobol_item(item: CobolDataItem) -> str | None:
    if _storage_children(item):
        return "alphanumeric"
    usage = (item.usage or "DISPLAY").upper().replace("-", "_")
    if usage in _PACKED_USAGES:
        return "packed"
    if usage in _BINARY_USAGES:
        return "binary"
    if usage in _FLOAT_USAGES:
        return "float"
    pic = item.picture_clause
    if pic is None:
        return None
    if pic.is_edited:
        return "alphanumeric"
    body = _PIC_REPEAT_RE.sub("", pic.pattern.upper())
    if body and set(body) <= {"S", "9", "V", "P"} and "9" in body:
        return "zoned"
    return "alphanumeric"


def _storage_children(item: CobolDataItem) -> list[CobolDataItem]:
    return [
        c
        for c in item.children
        if isinstance(c, CobolDataItem) and c.level not in (66, 77, 88)
    ]


def _item_width(item: CobolDataItem) -> int | None:
    if (
        not _storage_children(item)
        and item.picture_clause is None
        and not item.is_elementary_item()
    ):
        return None
    return item.calculate_size() or None


def _value_text(value_clause: str, width: int | None) -> str:
    text = str(value_clause).strip()
    upper = text.upper()
    if upper in _FIGURATIVE_CONSTANTS:
        return _FIGURATIVE_CONSTANTS[upper] * (width or 1)
    return text.strip("\"'")


def _extract_literal(source: str) -> str | None:
    if not source:
        return None
    s = source.strip()
    if len(s) >= 2 and (
        (s.startswith("'") and s.endswith("'"))
        or (s.startswith('"') and s.endswith('"'))
    ):
        return s[1:-1]
    upper = s.upper()
    if upper in _FIGURATIVE_CONSTANTS:
        return _FIGURATIVE_CONSTANTS[upper]
    core = s.lstrip("+-")
    if core.replace(".", "", 1).isdigit():
        return s
    return None


def _normalize_op(raw: str) -> str:
    op = "".join(raw.split()).upper()
    if op == "==":
        return "="
    if op in ("<>", "^=", "¬="):
        return "!="
    return op


def _flat_segment_names(segment_names: list[str | None]) -> list[str]:
    seen: list[str] = []
    for seg in segment_names:
        if not seg:
            continue
        for candidate in seg.split("/"):
            name = candidate.upper()
            if name not in seen:
                seen.append(name)
    return seen


def _is_digits(text: str) -> bool:
    core = text.lstrip("+-")
    return bool(core) and core.isdigit()


def _add_caveat(caveats: list[str], text: str) -> None:
    if text not in caveats:
        caveats.append(text)


def _line(call: IMSDLICall) -> int | None:
    location = getattr(call, "location", None)
    return getattr(location, "line", None)


def _where(call: IMSDLICall) -> str:
    line = _line(call)
    return f"line {line}" if line is not None else "a call"
