"""Structure-aware COBOL chunking for retrieval, indexing, and LLM workflows.

Splits a parsed COBOL program into paragraph- and section-bounded
:class:`CodeChunk` objects enriched with control-flow metadata (``callers``,
``callees``), referenced data items (``name``, ``role``, ``level``, ``pic``,
``def_line``), source-map origins, and top-level ``caveats``.

Uses :meth:`ProgramChunker.chunk` rather than ``analyze`` because chunking
requires the expanded source text alongside the AST.
"""

from __future__ import annotations

import hashlib
import json
import re
from collections.abc import Mapping
from dataclasses import dataclass, field
from typing import Any

from lucille.core.lines import split_source_lines

from ..models.data_items import CobolDataItem
from ..models.program import CobolDivision, CobolProgram, CobolSection
from ._procedures import ProcedureIndex, is_valid_procedure_name
from .caveats import (
    CAVEAT_ENVELOPE_KEY,
    build_caveat_envelope,
    call_caveats,
    flow_caveats,
    input_caveats,
    merge_caveats,
)
from .context import ProgramContext
from .program_flow.models import ProgramFlowReport
from .program_flow.scanner import LEADING_SENTENCES_NODE, leading_sentences
from .xref import (
    KIND_CONDITION_NAME,
    KIND_DATA_ITEM,
    KIND_FILE,
    ROLE_CONDITION,
    ROLE_READ,
    ROLE_SUBSCRIPT,
    ROLE_WRITE,
    XrefReport,
)

#: Flow edge types representing explicit procedure-to-procedure control transfer.
_PROCEDURE_TRANSFER_EDGES: frozenset[str] = frozenset(
    {
        "PERFORM",
        "PERFORM_THRU",
        "GOTO",
        "GOTO_DEPENDING",
        "SORT_INPUT_PROCEDURE",
        "SORT_INPUT_PROCEDURE_THRU",
        "SORT_OUTPUT_PROCEDURE",
        "SORT_OUTPUT_PROCEDURE_THRU",
        "MERGE_OUTPUT_PROCEDURE",
        "MERGE_OUTPUT_PROCEDURE_THRU",
        "XML_PROCESSING_PROCEDURE",
        "XML_PROCESSING_PROCEDURE_THRU",
        "CICS_HANDLE",
        "SQL_WHENEVER",
        "ALTER",
    }
)

#: Flow edge types recorded as outbound callees of a chunk.
_CALLEE_EDGE_TYPES: frozenset[str] = _PROCEDURE_TRANSFER_EDGES | frozenset(
    {"CALL", "CALL_DYNAMIC"}
)

#: Xref symbol kinds surfaced in ``CodeChunk.data_items``.
_DATA_XREF_KINDS: frozenset[str] = frozenset(
    {KIND_DATA_ITEM, KIND_CONDITION_NAME, KIND_FILE}
)

#: Roles that read a data item's value (combined with ``write`` -> ``read-write``).
_READ_LIKE_ROLES: frozenset[str] = frozenset(
    {ROLE_READ, ROLE_CONDITION, ROLE_SUBSCRIPT}
)

#: Matches a trailing ``END PROGRAM/CLASS/METHOD/...`` line (fixed or free format).
_END_PROGRAM_RE = re.compile(
    r"^\s*(?:.{6}\s)?\s*END\s+(?:PROGRAM|CLASS|METHOD|FUNCTION|FACTORY|OBJECT)\b",
    re.IGNORECASE,
)

#: Matches a subsequent unit's ``IDENTIFICATION`` / ``ID DIVISION`` header.
_ID_DIVISION_RE = re.compile(
    r"^\s*(?:.{6}\s)?\s*(?:IDENTIFICATION|ID)\s+DIVISION\b",
    re.IGNORECASE,
)

SourceMap = Mapping[int, tuple[str, int]]


@dataclass(frozen=True)
class ChunkOrigin:
    """Original source file and inclusive 1-based line range of a chunk."""

    file: str
    start_line: int
    end_line: int

    def to_dict(self) -> dict[str, Any]:
        return {
            "file": self.file,
            "start_line": self.start_line,
            "end_line": self.end_line,
        }


@dataclass(frozen=True)
class ChunkDataItem:
    """A data item, condition name, or file referenced or defined in a chunk."""

    name: str
    role: str
    level: int | None
    pic: str | None
    def_line: int | None
    roles: tuple[str, ...] = ()
    def_file: str | None = None

    def to_dict(self) -> dict[str, Any]:
        result: dict[str, Any] = {
            "name": self.name,
            "role": self.role,
            "level": self.level,
            "pic": self.pic,
            "def_line": self.def_line,
        }
        if len(self.roles) > 1:
            result["roles"] = list(self.roles)
        if self.def_file is not None:
            result["def_file"] = self.def_file
        return result


@dataclass
class CodeChunk:
    """One structure-aware chunk of COBOL source with static metadata."""

    id: str
    kind: str  # "paragraph", "section", or "data-section"
    program_id: str
    name: str
    section: str | None
    paragraph: str | None
    text: str
    line_count: int
    origin: ChunkOrigin
    callers: list[str] = field(default_factory=list)
    callees: list[str] = field(default_factory=list)
    data_items: list[ChunkDataItem] = field(default_factory=list)
    included_files: list[str] = field(default_factory=list)
    part_index: int | None = None
    total_parts: int | None = None
    prev_chunk_id: str | None = None
    next_chunk_id: str | None = None

    def to_dict(self) -> dict[str, Any]:
        result: dict[str, Any] = {
            "id": self.id,
            "kind": self.kind,
            "program_id": self.program_id,
            "name": self.name,
            "section": self.section,
            "paragraph": self.paragraph,
            "origin": self.origin.to_dict(),
            "line_count": self.line_count,
            "text": self.text,
            "callers": list(self.callers),
            "callees": list(self.callees),
            "data_items": [item.to_dict() for item in self.data_items],
        }
        if self.included_files:
            result["included_files"] = list(self.included_files)
        if self.part_index is not None:
            result["part_index"] = self.part_index
            result["total_parts"] = self.total_parts
            result["prev_chunk_id"] = self.prev_chunk_id
            result["next_chunk_id"] = self.next_chunk_id
        return result


@dataclass
class ChunksReport:
    """All chunks emitted for one COBOL program unit, with report caveats."""

    program_id: str
    chunks: list[CodeChunk] = field(default_factory=list)
    caveats: list[str] = field(default_factory=list)
    source_file: str | None = None

    def to_dict(self) -> dict[str, Any]:
        result: dict[str, Any] = {
            "program_id": self.program_id,
            "chunk_count": len(self.chunks),
            "chunks": [chunk.to_dict() for chunk in self.chunks],
            "caveats": list(self.caveats),
        }
        if self.source_file is not None:
            result["source_file"] = self.source_file
        return result

    def to_jsonl(self, *, include_caveat_envelope: bool = False) -> str:
        """Render one compact JSON object per chunk, newline-delimited."""
        if not self.chunks:
            return ""
        envelope = (
            build_caveat_envelope(self.caveats).to_dict()
            if include_caveat_envelope
            else None
        )
        records: list[str] = []
        for chunk in self.chunks:
            payload = chunk.to_dict()
            payload["caveats"] = list(self.caveats)
            if envelope is not None:
                payload[CAVEAT_ENVELOPE_KEY] = envelope
            records.append(json.dumps(payload, separators=(",", ":")))
        return "\n".join(records) + "\n"


@dataclass(frozen=True)
class _RawSpan:
    """Internal structural span before optional ``--max-lines`` splitting."""

    kind: str
    key: str
    name: str
    section: str | None
    paragraph: str | None
    start_line: int
    end_line: int
    data_section: CobolSection | None = None


@dataclass(frozen=True)
class _DataLookup:
    """Fast lookup of PICTURE clauses from AST data item declarations."""

    by_name_line: dict[tuple[str, int], str | None]
    by_name: dict[str, str | None]

    def pic_for(self, name: str, def_line: int | None) -> str | None:
        upper = name.upper()
        if def_line is not None and (upper, def_line) in self.by_name_line:
            return self.by_name_line[(upper, def_line)]
        return self.by_name.get(upper)


def _build_data_lookup(ast: CobolProgram) -> _DataLookup:
    by_name_line: dict[tuple[str, int], str | None] = {}
    by_name: dict[str, str | None] = {}
    for item in ast.get_data_items():
        upper = item.name.upper()
        pic = item.picture_clause.pattern if item.picture_clause is not None else None
        line = item.location.line if item.location is not None else 0
        if line > 0:
            by_name_line[(upper, line)] = pic
        by_name.setdefault(upper, pic)
    return _DataLookup(by_name_line=by_name_line, by_name=by_name)


def _chunk_id(
    program_id: str,
    kind: str,
    section: str | None,
    paragraph: str | None,
    text: str,
    part_index: int | None = None,
) -> str:
    """Deterministic stable chunk ID: ``<PROGRAM>::<SECTION>::<LEAF>::<sha8>``."""
    prog = (program_id or "UNKNOWN").upper()
    if kind == "data-section":
        sec_label = "DATA"
        leaf_label = (section or "DATA").upper()
    elif kind == "section":
        sec_label = (section or "PROCEDURE").upper()
        leaf_label = "SECTION"
    else:
        sec_label = (section or "PROCEDURE").upper()
        leaf_label = (paragraph or "MAIN").upper()
    base = f"{prog}::{sec_label}::{leaf_label}"
    if part_index is not None:
        base = f"{base}#part{part_index}"
    digest = hashlib.sha256(f"{base}\0{text}".encode()).hexdigest()[:8]
    return f"{base}::{digest}"


def _trim_trailing_blanks(lines: list[str], start_line: int, end_line: int) -> int:
    """Shrink *end_line* past trailing blank lines, keeping at least *start_line*."""
    clamped = min(end_line, len(lines))
    while clamped > start_line and not lines[clamped - 1].strip():
        clamped -= 1
    return clamped


def _is_comment_line(line: str) -> bool:
    stripped = line.lstrip(" \t")
    if stripped.startswith("*>"):
        return True
    return len(line) > 6 and line[6] in "*/"


def _unit_end_line(ast: CobolProgram, lines: list[str]) -> int:
    """Last 1-based line belonging to *ast* (excluding contained/following units)."""
    total = len(lines)
    if total == 0:
        return 0
    unit_start = ast.location.line if ast.location and ast.location.line > 0 else 1
    proc_div = ast.procedure_division
    proc_start = (
        proc_div.location.line if proc_div and proc_div.location else unit_start
    )
    limit = total
    for contained in ast.contained_programs:
        c_line = contained.location.line if contained.location else 0
        if c_line > unit_start:
            limit = min(limit, c_line - 1)
    scan_from = max(unit_start + 1, proc_start)
    for line_no in range(scan_from, limit + 1):
        line = lines[line_no - 1]
        if _is_comment_line(line):
            continue
        if _END_PROGRAM_RE.match(line) or _ID_DIVISION_RE.match(line):
            limit = min(limit, line_no - 1)
            break
    while limit > proc_start and (
        not lines[limit - 1].strip() or _END_PROGRAM_RE.match(lines[limit - 1])
    ):
        limit -= 1
    return limit


def _section_has_own_body(section: CobolSection) -> bool:
    """True when a PROCEDURE section has direct statements or no named paragraphs."""
    has_named = any(
        is_valid_procedure_name(p.paragraph_name) for p in section.paragraphs
    )
    if not has_named:
        return True
    return any(not p.paragraph_name and p.statements for p in section.paragraphs)


def _procedure_spans(
    proc_div: CobolDivision,
    index: ProcedureIndex,
    lines: list[str],
    unit_end: int,
) -> tuple[list[_RawSpan], set[str]]:
    """Compute ordered spans for procedures and the set of container-only sections."""
    records: list[tuple[int, int, _RawSpan | None]] = []
    container_sections: set[str] = set()
    seq = 0

    leading = leading_sentences(proc_div)
    if leading is not None and leading.location and leading.location.line > 0:
        span = _RawSpan(
            kind="paragraph",
            key=LEADING_SENTENCES_NODE,
            name=LEADING_SENTENCES_NODE,
            section=None,
            paragraph=LEADING_SENTENCES_NODE,
            start_line=leading.location.line,
            end_line=unit_end,
        )
        records.append((leading.location.line, seq, span))
        seq += 1

    for entry in index.entries:
        line = entry.location.line if entry.location else 0
        if line <= 0:
            continue
        if entry.procedure_type == "SECTION":
            section_node = entry.node
            if isinstance(section_node, CobolSection) and not _section_has_own_body(
                section_node
            ):
                container_sections.add(entry.key)
                records.append((line, seq, None))
            else:
                records.append(
                    (
                        line,
                        seq,
                        _RawSpan(
                            kind="section",
                            key=entry.key,
                            name=entry.name,
                            section=entry.name,
                            paragraph=None,
                            start_line=line,
                            end_line=unit_end,
                        ),
                    )
                )
        else:
            records.append(
                (
                    line,
                    seq,
                    _RawSpan(
                        kind="paragraph",
                        key=entry.key,
                        name=entry.name,
                        section=entry.section,
                        paragraph=entry.name,
                        start_line=line,
                        end_line=unit_end,
                    ),
                )
            )
        seq += 1

    records.sort(key=lambda item: (item[0], item[1]))
    spans: list[_RawSpan] = []
    for idx, (start_line, _, raw) in enumerate(records):
        if raw is None:
            continue
        next_start = records[idx + 1][0] - 1 if idx + 1 < len(records) else unit_end
        end_line = _trim_trailing_blanks(lines, start_line, max(start_line, next_start))
        spans.append(
            _RawSpan(
                kind=raw.kind,
                key=raw.key,
                name=raw.name,
                section=raw.section,
                paragraph=raw.paragraph,
                start_line=start_line,
                end_line=end_line,
            )
        )
    return spans, container_sections


def _data_section_spans(
    ast: CobolProgram, lines: list[str], unit_end: int
) -> list[_RawSpan]:
    """Compute ordered spans for DATA DIVISION sections."""
    data_div = ast.get_division("DATA")
    if data_div is None or not data_div._sections:
        return []
    proc_div = ast.procedure_division
    proc_line = proc_div.location.line if proc_div and proc_div.location else 0
    data_end = proc_line - 1 if proc_line > 1 else unit_end

    sections = sorted(
        (
            sec
            for sec in data_div._sections.values()
            if sec.location is not None and sec.location.line > 0
        ),
        key=lambda sec: sec.location.line,
    )
    spans: list[_RawSpan] = []
    for idx, section in enumerate(sections):
        start_line = section.location.line
        next_end = (
            sections[idx + 1].location.line - 1 if idx + 1 < len(sections) else data_end
        )
        end_line = _trim_trailing_blanks(lines, start_line, max(start_line, next_end))
        sec_name = (section.section_name or "DATA").upper()
        spans.append(
            _RawSpan(
                kind="data-section",
                key=f"DATA::{sec_name}",
                name=sec_name,
                section=sec_name,
                paragraph=None,
                start_line=start_line,
                end_line=end_line,
                data_section=section,
            )
        )
    return spans


def _build_flow_maps(
    flow: ProgramFlowReport,
    index: ProcedureIndex | None,
    container_sections: set[str],
) -> tuple[dict[str, set[str]], dict[str, list[tuple[int, str]]]]:
    """Index procedure callers and outbound callee edges from *flow*."""
    callers: dict[str, set[str]] = {}
    callee_edges: dict[str, list[tuple[int, str]]] = {}

    for edge in flow.edges:
        edge_type = edge.edge_type.value
        if edge_type not in _CALLEE_EDGE_TYPES:
            continue
        edge_line = edge.location.line if edge.location else 0
        out = callee_edges.setdefault(edge.source, [])
        out.append((edge_line, edge.target))
        if edge.thru_target:
            out.append((edge_line, edge.thru_target))
        if edge_type not in _PROCEDURE_TRANSFER_EDGES:
            continue
        _record_caller(callers, edge.target, edge.source, index, container_sections)
        if edge.thru_target:
            _record_caller(
                callers, edge.thru_target, edge.source, index, container_sections
            )
        for member in edge.range_members:
            _record_caller(callers, member, edge.source, index, container_sections)
    return callers, callee_edges


def _record_caller(
    callers: dict[str, set[str]],
    target: str,
    source: str,
    index: ProcedureIndex | None,
    container_sections: set[str],
) -> None:
    callers.setdefault(target, set()).add(source)
    if index is not None and target in container_sections:
        for para_key in index.section_paragraphs(target):
            callers.setdefault(para_key, set()).add(source)


def _summarize_role(roles: set[str]) -> str:
    """Collapse one symbol's observed roles in a chunk into a primary role."""
    if len(roles) == 1:
        return next(iter(roles))
    if ROLE_WRITE in roles and roles & _READ_LIKE_ROLES:
        return "read-write"
    if ROLE_WRITE in roles:
        return ROLE_WRITE
    if ROLE_READ in roles:
        return ROLE_READ
    return sorted(roles)[0]


def _resolve_origin(
    start_line: int,
    end_line: int,
    source_map: SourceMap | None,
    default_file: str,
) -> tuple[ChunkOrigin, list[str]]:
    """Map expanded lines back to their origin file and line range."""
    if not source_map:
        return ChunkOrigin(default_file, start_line, end_line), []
    mapped = [
        source_map[line]
        for line in range(start_line, end_line + 1)
        if line in source_map
    ]
    if not mapped:
        return ChunkOrigin(default_file, start_line, end_line), []
    primary_file, orig_start = mapped[0]
    same_file_lines = [orig_ln for f, orig_ln in mapped if f == primary_file]
    orig_end = max(same_file_lines) if same_file_lines else orig_start
    included = list(dict.fromkeys(f for f, _ in mapped if f != primary_file))
    return ChunkOrigin(primary_file, orig_start, max(orig_start, orig_end)), included


def _map_def_location(
    raw_line: int | None,
    source_map: SourceMap | None,
    chunk_file: str,
) -> tuple[int | None, str | None]:
    if raw_line is None or not source_map or raw_line not in source_map:
        return raw_line, None
    def_file, orig_line = source_map[raw_line]
    return orig_line, (def_file if def_file != chunk_file else None)


def _procedure_data_items(
    xref: XrefReport,
    lookup: _DataLookup,
    start_line: int,
    end_line: int,
    source_map: SourceMap | None,
    chunk_file: str,
) -> list[ChunkDataItem]:
    """Collect data items referenced within ``[start_line, end_line]``."""
    items: list[ChunkDataItem] = []
    for entry in xref.entries:
        if entry.kind not in _DATA_XREF_KINDS:
            continue
        roles = {
            ref.role
            for ref in entry.references
            if ref.location is not None and start_line <= ref.location.line <= end_line
        }
        if not roles:
            continue
        raw_def = entry.definition.line if entry.definition is not None else None
        def_line, def_file = _map_def_location(raw_def, source_map, chunk_file)
        items.append(
            ChunkDataItem(
                name=entry.qualified_name or entry.name,
                role=_summarize_role(roles),
                level=entry.level,
                pic=lookup.pic_for(entry.name, raw_def),
                def_line=def_line,
                roles=tuple(sorted(roles)),
                def_file=def_file,
            )
        )
    items.sort(key=lambda item: (item.name, item.def_line or 0))
    return items


def _section_defined_items(
    section: CobolSection,
    start_line: int,
    end_line: int,
    source_map: SourceMap | None,
    chunk_file: str,
) -> list[ChunkDataItem]:
    """Collect named data items declared inside a DATA DIVISION slice."""
    all_items: list[CobolDataItem] = []
    for root in section.data_items:
        all_items.append(root)
        all_items.extend(
            child
            for child in root.get_all_children()
            if isinstance(child, CobolDataItem)
        )
    items: list[ChunkDataItem] = []
    for item in all_items:
        if item.is_filler:
            continue
        line = item.location.line if item.location is not None else 0
        if not (start_line <= line <= end_line):
            continue
        def_line, def_file = _map_def_location(line, source_map, chunk_file)
        pic = item.picture_clause.pattern if item.picture_clause is not None else None
        items.append(
            ChunkDataItem(
                name=item.name.upper(),
                role="definition",
                level=item.level,
                pic=pic,
                def_line=def_line,
                def_file=def_file,
            )
        )
    items.sort(key=lambda item: (item.def_line or 0, item.name))
    return items


def _slice_callees(
    edges: list[tuple[int, str]],
    start_line: int,
    end_line: int,
    is_split: bool,
    is_first_part: bool,
) -> list[str]:
    if not edges:
        return []
    if not is_split:
        return sorted({target for _, target in edges})
    return sorted(
        {
            target
            for line, target in edges
            if (start_line <= line <= end_line) or (is_first_part and line <= 0)
        }
    )


def _line_slices(
    start_line: int, end_line: int, max_lines: int | None
) -> list[tuple[int, int]]:
    """Partition ``[start_line, end_line]`` into slices of at most *max_lines*."""
    if max_lines is None or (end_line - start_line + 1) <= max_lines:
        return [(start_line, end_line)]
    slices: list[tuple[int, int]] = []
    cur = start_line
    while cur <= end_line:
        stop = min(end_line, cur + max_lines - 1)
        slices.append((cur, stop))
        cur = stop + 1
    return slices


def _link_continuations(parts: list[CodeChunk]) -> list[CodeChunk]:
    """Wire ``prev_chunk_id`` / ``next_chunk_id`` across split continuation parts."""
    total = len(parts)
    if total <= 1:
        return parts
    for idx, chunk in enumerate(parts):
        chunk.part_index = idx + 1
        chunk.total_parts = total
        chunk.prev_chunk_id = parts[idx - 1].id if idx > 0 else None
        chunk.next_chunk_id = parts[idx + 1].id if idx + 1 < total else None
    return parts


class ProgramChunker:
    """Split a parsed COBOL program into structure-aware :class:`CodeChunk`s."""

    def chunk(
        self,
        ast: CobolProgram,
        source_text: str,
        *,
        source_map: SourceMap | None = None,
        source_file: str | None = None,
        include_data: bool = False,
        max_lines: int | None = None,
        context: ProgramContext | None = None,
    ) -> ChunksReport:
        """Build a :class:`ChunksReport` for *ast* and its *source_text*.

        Args:
            ast: Parsed :class:`CobolProgram` (must correspond to *source_text*).
            source_text: Expanded COBOL source text that produced *ast*.
            source_map: Optional expanded-line -> ``(file, line)`` map from
                copybook expansion.
            source_file: Path of the source file (used for ``origin.file`` when
                no *source_map* covers a line).
            include_data: Also emit chunks for DATA DIVISION sections.
            max_lines: Split any chunk exceeding *max_lines* lines into linked
                continuation chunks. Must be ``>= 1`` if provided.
            context: Optional shared :class:`ProgramContext` to reuse memoized
                flow graph and cross-reference reports.
        """
        if max_lines is not None and max_lines < 1:
            raise ValueError("max_lines must be >= 1")

        ctx = context if context is not None else ProgramContext(ast)
        flow = ctx.flow
        xref = ctx.xref
        caveats = merge_caveats(
            input_caveats(ast),
            flow_caveats(flow),
            call_caveats(ast),
            xref.caveats,
        )
        program_id = ast.program_name or "UNKNOWN"
        lines = split_source_lines(source_text)
        if not lines:
            return ChunksReport(
                program_id=program_id,
                chunks=[],
                caveats=caveats,
                source_file=source_file,
            )

        unit_end = _unit_end_line(ast, lines)
        default_file = source_file or "<memory>"
        data_lookup = _build_data_lookup(ast)

        spans: list[_RawSpan] = []
        if include_data:
            spans.extend(_data_section_spans(ast, lines, unit_end))

        container_sections: set[str] = set()
        if ast.procedure_division is not None and ctx.procedures is not None:
            proc_spans, container_sections = _procedure_spans(
                ast.procedure_division, ctx.procedures, lines, unit_end
            )
            spans.extend(proc_spans)

        callers_map, callee_edges = _build_flow_maps(
            flow, ctx.procedures, container_sections
        )

        chunks: list[CodeChunk] = []
        for span in spans:
            chunks.extend(
                self._emit_span(
                    span=span,
                    program_id=program_id,
                    lines=lines,
                    max_lines=max_lines,
                    source_map=source_map,
                    default_file=default_file,
                    xref=xref,
                    data_lookup=data_lookup,
                    callers=sorted(callers_map.get(span.key, ())),
                    callee_edges=callee_edges.get(span.key, []),
                )
            )

        return ChunksReport(
            program_id=program_id,
            chunks=chunks,
            caveats=caveats,
            source_file=source_file,
        )

    def _emit_span(
        self,
        *,
        span: _RawSpan,
        program_id: str,
        lines: list[str],
        max_lines: int | None,
        source_map: SourceMap | None,
        default_file: str,
        xref: XrefReport,
        data_lookup: _DataLookup,
        callers: list[str],
        callee_edges: list[tuple[int, str]],
    ) -> list[CodeChunk]:
        slices = _line_slices(span.start_line, span.end_line, max_lines)
        is_split = len(slices) > 1
        parts: list[CodeChunk] = []
        for idx, (s_start, s_end) in enumerate(slices):
            part_index = idx + 1 if is_split else None
            slice_lines = lines[s_start - 1 : s_end]
            text = "\n".join(slice_lines)
            origin, included_files = _resolve_origin(
                s_start, s_end, source_map, default_file
            )
            if span.kind == "data-section" and span.data_section is not None:
                data_items = _section_defined_items(
                    span.data_section, s_start, s_end, source_map, origin.file
                )
                part_callers: list[str] = []
                part_callees: list[str] = []
            else:
                data_items = _procedure_data_items(
                    xref, data_lookup, s_start, s_end, source_map, origin.file
                )
                part_callers = list(callers)
                part_callees = _slice_callees(
                    callee_edges, s_start, s_end, is_split, idx == 0
                )
            parts.append(
                CodeChunk(
                    id=_chunk_id(
                        program_id,
                        span.kind,
                        span.section,
                        span.paragraph,
                        text,
                        part_index=part_index,
                    ),
                    kind=span.kind,
                    program_id=program_id,
                    name=span.name,
                    section=span.section,
                    paragraph=span.paragraph,
                    text=text,
                    line_count=len(slice_lines),
                    origin=origin,
                    callers=part_callers,
                    callees=part_callees,
                    data_items=data_items,
                    included_files=included_files,
                )
            )
        return _link_continuations(parts)


__all__ = [
    "ChunkDataItem",
    "ChunkOrigin",
    "ChunksReport",
    "CodeChunk",
    "ProgramChunker",
]
