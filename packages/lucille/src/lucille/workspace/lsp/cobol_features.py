"""COBOL LSP feature providers backed by ``lucille.cobol.api``.

Provides diagnostics, document symbols, hover (with PIC/USAGE/byte-offset/xref/
complexity), go-to-definition (intra-file, copybook, and cross-program CALL/CICS),
find-references, CodeLens, completion, formatting, and safe AST/XREF rename.
"""

from __future__ import annotations

import logging
import re
from collections.abc import Callable
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Literal

from lucille.cobol import api as cobol_api
from lucille.cobol import ast as cobol_ast
from lucille.core.lines import split_source_lines
from lucille.workspace.lsp.documents import OpenDocument, is_copybook_path
from lucille.workspace.lsp.protocol import (
    COMP_ENUM_MEMBER,
    COMP_FIELD,
    COMP_FUNCTION,
    COMP_KEYWORD,
    COMP_VARIABLE,
    DIAG_ERROR,
    DIAG_HINT,
    DIAG_INFO,
    DIAG_WARNING,
    SYM_CLASS,
    SYM_CONSTANT,
    SYM_FIELD,
    SYM_FUNCTION,
    SYM_MODULE,
    SYM_NAMESPACE,
    lsp_location,
    lsp_range,
    path_to_uri,
)
from lucille.workspace.lsp.workspace_index import WorkspaceIndex

logger = logging.getLogger(__name__)

_FIXED_CODE_START = 7
_FIXED_TEXT_START = 6
_FIXED_CODE_END = 72

_SEVERITY_MAP: dict[str, int] = {
    "error": DIAG_ERROR,
    "warning": DIAG_WARNING,
    "info": DIAG_INFO,
    "hint": DIAG_HINT,
}

_COPY_LINE_RE = re.compile(
    r"\bCOPY\s+(?:['\"])?([A-Za-z0-9_$-]+)(?:['\"])?", re.IGNORECASE
)
_CALL_LINE_RE = re.compile(
    r"\b(?:CALL|PROGRAM\s*\()\s*['\"]([A-Za-z0-9_$-]+)['\"]", re.IGNORECASE
)
_QUALIFIER_AFTER_RE = re.compile(r"^\s+(?:OF|IN)\s+([A-Za-z0-9_$-]+)", re.IGNORECASE)
_DIRECTIVE_LINE_RE = re.compile(
    r"^(?:>>|\$(?:SET|IF|ELSE|END|REGION|END-REGION|DISPLAY)\b"
    r"|(?:CBL|PROCESS)(?:\s|$)|TITLE\s+['\"]|REPLACE\s+)",
    re.IGNORECASE,
)
_STAR_DIRECTIVE_RE = re.compile(r"^\*(?:CBL|CONTROL)(?:\s|$)", re.IGNORECASE)
_COPY_WORD_RE = re.compile(r"(?<![A-Za-z0-9_-])COPY(?![A-Za-z0-9_-])", re.IGNORECASE)
_EXEC_SQL_INCLUDE_RE = re.compile(
    r"(?<![A-Za-z0-9_-])EXEC\s+SQL\s+INCLUDE(?![A-Za-z0-9_-])",
    re.IGNORECASE,
)

_COBOL_KEYWORDS: tuple[str, ...] = (
    "ACCEPT",
    "ADD",
    "CALL",
    "CLOSE",
    "COMPUTE",
    "CONTINUE",
    "COPY",
    "DELETE",
    "DISPLAY",
    "DIVIDE",
    "ELSE",
    "END-CALL",
    "END-COMPUTE",
    "END-EVALUATE",
    "END-EXEC",
    "END-IF",
    "END-PERFORM",
    "END-READ",
    "END-RETURN",
    "END-SEARCH",
    "END-STRING",
    "END-UNSTRING",
    "END-WRITE",
    "EVALUATE",
    "EXEC CICS",
    "EXEC DLI",
    "EXEC SQL",
    "EXIT",
    "GO TO",
    "GOBACK",
    "IF",
    "INITIALIZE",
    "INSPECT",
    "MOVE",
    "MULTIPLY",
    "OPEN",
    "PERFORM",
    "PIC",
    "READ",
    "REDEFINES",
    "RETURN",
    "REWRITE",
    "SEARCH",
    "SET",
    "START",
    "STOP RUN",
    "STRING",
    "SUBTRACT",
    "UNSTRING",
    "USAGE",
    "VALUE",
    "WHEN",
    "WRITE",
)


@dataclass
class CobolAnalysis:
    """Cached parse + analysis bundle for a single open COBOL document."""

    parse_result: cobol_api.ParseResult
    ast: cobol_ast.CobolProgram | None
    source_map: dict[int, tuple[str, int]] | None
    source_name: str
    is_copybook: bool
    wrapped: bool = False
    is_fixed: bool = True
    free_flags: list[bool] = field(default_factory=list)
    xref: cobol_api.XrefReport | None = None
    data_items: dict[str, dict[str, Any]] | None = None
    complexity: dict[str, dict[str, Any]] | None = None
    lint_findings: list[Any] | None = None

    def is_line_fixed(self, line_0: int) -> bool:
        """Return True if 0-based *line_0* uses fixed-format columns."""
        if not self.is_fixed:
            return False
        if 0 <= line_0 < len(self.free_flags):
            return not self.free_flags[line_0]
        return True


def analyze_cobol(doc: OpenDocument, index: WorkspaceIndex) -> CobolAnalysis:
    """Parse (or return cached) COBOL AST for *doc*."""
    cached = doc.cache.get("cobol")
    if isinstance(cached, CobolAnalysis):
        return cached

    source_name = str(doc.path) if doc.path is not None else doc.uri
    copybook = is_copybook_path(doc.path)
    copybook_paths = index.copybook_paths(doc.path)
    result, was_wrapped = _parse_source(doc.text, source_name, copybook_paths, copybook)
    source_map: dict[int, tuple[str, int]] | None = getattr(
        result, "expansion_source_map", None
    )
    if was_wrapped:
        is_fixed = bool(cobol_api.looks_fixed_format(doc.text))
    else:
        is_fixed = bool(
            cobol_api.detect_fixed_format(cobol_api.strip_compiler_directives(doc.text))
        )
    free_flags = cobol_api.free_format_flags(doc.lines) if is_fixed else []
    bundle = CobolAnalysis(
        parse_result=result,
        ast=result.ast,
        source_map=source_map,
        source_name=source_name,
        is_copybook=copybook,
        wrapped=was_wrapped,
        is_fixed=is_fixed,
        free_flags=free_flags,
    )
    doc.cache["cobol"] = bundle
    return bundle


def _parse_source(
    text: str,
    source_name: str,
    copybook_paths: list[str],
    is_copybook: bool,
) -> tuple[cobol_api.ParseResult, bool]:
    if is_copybook and "IDENTIFICATION DIVISION" not in text.upper():
        wrapped = cobol_api.wrap_copybook_fragment(text)
        if wrapped is not None:
            parsed = cobol_api.parse_cobol(
                wrapped,
                error_recovery=cobol_api.ErrorRecoveryMode.COLLECT_ALL,
            )
            return parsed, True
    result: cobol_api.ParseResult = cobol_api.parse_cobol_with_expansion(
        text,
        source_name,
        copybook_paths=copybook_paths,
        skip_missing_copybooks=True,
        error_recovery=cobol_api.ErrorRecoveryMode.COLLECT_ALL,
    )
    return result, False


def _ensure_xref(bundle: CobolAnalysis) -> cobol_api.XrefReport | None:
    if bundle.xref is None and bundle.ast is not None:
        try:
            bundle.xref = cobol_api.XrefAnalyzer().analyze(bundle.ast)
        except Exception as exc:
            logger.debug(
                "XrefAnalyzer failed for %s: %s", bundle.source_name, exc, exc_info=True
            )
    return bundle.xref


def _ensure_data_items(bundle: CobolAnalysis) -> dict[str, dict[str, Any]]:
    if bundle.data_items is not None:
        return bundle.data_items
    mapping: dict[str, dict[str, Any]] = {}
    if bundle.ast is not None:
        try:
            raw = cobol_api.compute_program_data_items(bundle.ast)
            for item in raw.get("items", []):
                name = str(item.get("name", "")).upper()
                if name and name not in mapping:
                    mapping[name] = item
                qname = str(item.get("qualified_name", "")).upper()
                if qname:
                    mapping[qname] = item
        except Exception as exc:
            logger.debug(
                "compute_program_data_items failed for %s: %s",
                bundle.source_name,
                exc,
                exc_info=True,
            )
    bundle.data_items = mapping
    return mapping


def _ensure_complexity(bundle: CobolAnalysis) -> dict[str, dict[str, Any]]:
    if bundle.complexity is not None:
        return bundle.complexity
    mapping: dict[str, dict[str, Any]] = {}
    if bundle.ast is not None and not bundle.wrapped:
        try:
            report = cobol_api.ComplexityAnalyzer().analyze(bundle.ast)
            for proc in report.to_dict().get("procedures", []):
                name = str(proc.get("name", "")).upper()
                if name:
                    mapping[name] = proc
        except Exception as exc:
            logger.debug(
                "ComplexityAnalyzer failed for %s: %s",
                bundle.source_name,
                exc,
                exc_info=True,
            )
    bundle.complexity = mapping
    return mapping


def _make_buffer_reader(
    bundle: CobolAnalysis, doc: OpenDocument
) -> Callable[[str], str | None]:
    def read_text(path: str) -> str | None:
        if _same_source(path, bundle.source_name, doc.path):
            return doc.text
        try:
            return cobol_api.read_program_source(path)
        except Exception as exc:
            logger.debug("Could not read %s for suppressions: %s", path, exc)
            return None

    return read_text


def _make_column_offset_fn(
    bundle: CobolAnalysis, doc: OpenDocument
) -> Callable[[str, int], int | None]:
    ext_layouts: dict[str, tuple[int, list[bool]] | None] = {}

    def column_offset(path: str, line_1: int) -> int | None:
        if _same_source(path, bundle.source_name, doc.path):
            if not bundle.is_line_fixed(line_1 - 1):
                return 0
            return cobol_api.fixed_format_column_offset(True, True)
        if path not in ext_layouts:
            ext_layouts[path] = _external_file_layout(path, bundle.is_fixed)
        known = ext_layouts[path]
        if known is None:
            return None
        offset, flags = known
        if 0 < line_1 <= len(flags) and flags[line_1 - 1]:
            return 0
        return offset

    return column_offset


def _external_file_layout(
    path: str, parsed_fixed: bool
) -> tuple[int, list[bool]] | None:
    try:
        text = cobol_api.read_program_source(path)
    except Exception as exc:
        logger.debug("Could not read %s for column offsets: %s", path, exc)
        return None
    file_fixed = bool(cobol_api.looks_fixed_format(text, default=parsed_fixed))
    offset = cobol_api.fixed_format_column_offset(parsed_fixed, file_fixed)
    flags = cobol_api.free_format_flags(split_source_lines(text)) if file_fixed else []
    return (offset, flags)


def _error_line_col(err: Any) -> tuple[int, int]:
    line = getattr(err, "line_number", None)
    col = getattr(err, "column", None)
    loc = getattr(err, "location", None)
    if (not isinstance(line, int) or line <= 0) and loc is not None:
        line = getattr(loc, "line", None)
    if (not isinstance(col, int) or col <= 0) and loc is not None:
        col = getattr(loc, "column", None)
    return (
        int(line) if isinstance(line, int) and line > 0 else 1,
        int(col) if isinstance(col, int) and col > 0 else 1,
    )


def cobol_diagnostics(doc: OpenDocument, index: WorkspaceIndex) -> list[dict[str, Any]]:
    """Compute LSP diagnostics for a COBOL program or copybook."""
    bundle = analyze_cobol(doc, index)
    if bundle.wrapped:
        return _copybook_parse_diagnostics(bundle, doc)
    if bundle.ast is None:
        return _raw_parse_error_diagnostics(bundle, doc)

    col_offset_fn = _make_column_offset_fn(bundle, doc)
    try:
        lint_report = cobol_api.LintAnalyzer().analyze(bundle.ast)
        cobol_api.add_parse_errors(lint_report, bundle.parse_result.errors)
        if bundle.source_map is not None:
            cobol_api.apply_lint_source_map(
                lint_report, bundle.source_map, column_offset=col_offset_fn
            )
        cobol_api.apply_suppressions(
            lint_report,
            bundle.source_name,
            read_text=_make_buffer_reader(bundle, doc),
        )
        cfg = index.project_config
        if cfg is not None and cfg.lint.severity:
            cobol_api.apply_severity_overrides(lint_report, dict(cfg.lint.severity))
        bundle.lint_findings = list(lint_report.findings)
    except Exception as exc:
        logger.debug(
            "LintAnalyzer failed for %s: %s", bundle.source_name, exc, exc_info=True
        )
        return _raw_parse_error_diagnostics(bundle, doc)

    return _findings_to_lsp(bundle.lint_findings, bundle, doc, col_offset_fn)


def _copybook_parse_diagnostics(
    bundle: CobolAnalysis, doc: OpenDocument
) -> list[dict[str, Any]]:
    offset = cobol_api.WRAPPER_HEAD_LINES
    col_shift = cobol_api.fixed_format_column_offset(True, bundle.is_fixed)
    diagnostics: list[dict[str, Any]] = []
    for err in bundle.parse_result.errors:
        line_1, col_1 = _error_line_col(err)
        line_0 = max(0, line_1 - offset - 1)
        shift = col_shift if bundle.is_line_fixed(line_0) else 0
        col_0 = max(0, col_1 + shift - 1)
        line_len = (
            len(doc.lines[line_0].rstrip()) if line_0 < len(doc.lines) else col_0 + 1
        )
        diagnostics.append(
            {
                "range": doc.to_lsp_range(
                    line_0, col_0, line_0, max(col_0 + 1, line_len)
                ),
                "severity": DIAG_ERROR,
                "source": "lucille",
                "code": "parse-error",
                "message": str(getattr(err, "message", None) or err),
            }
        )
    return diagnostics


def _raw_parse_error_diagnostics(
    bundle: CobolAnalysis, doc: OpenDocument
) -> list[dict[str, Any]]:
    col_offset_fn = _make_column_offset_fn(bundle, doc)
    diagnostics: list[dict[str, Any]] = []
    for err in bundle.parse_result.errors:
        raw_line, raw_col = _error_line_col(err)
        origin_file = bundle.source_name
        line_1 = raw_line
        if bundle.source_map is not None and raw_line in bundle.source_map:
            origin_file, line_1 = bundle.source_map[raw_line]
            if not _same_source(origin_file, bundle.source_name, doc.path):
                continue
        col_shift = col_offset_fn(origin_file, line_1) or 0
        line_0 = max(0, line_1 - 1)
        col_0 = max(0, raw_col + col_shift - 1)
        line_len = (
            len(doc.lines[line_0].rstrip()) if line_0 < len(doc.lines) else col_0 + 1
        )
        diagnostics.append(
            {
                "range": doc.to_lsp_range(
                    line_0, col_0, line_0, max(col_0 + 1, line_len)
                ),
                "severity": DIAG_ERROR,
                "source": "lucille",
                "code": "parse-error",
                "message": str(getattr(err, "message", None) or err),
            }
        )
    return diagnostics


def _findings_to_lsp(
    findings: list[Any],
    bundle: CobolAnalysis,
    doc: OpenDocument,
    col_offset_fn: Callable[[str, int], int | None],
) -> list[dict[str, Any]]:
    diagnostics: list[dict[str, Any]] = []
    for finding in findings:
        origin_file = getattr(finding, "origin_file", None)
        if origin_file is not None and not _same_source(
            origin_file, bundle.source_name, doc.path
        ):
            continue
        line_1 = int(
            getattr(finding, "origin_line", None)
            or (finding.location.line if finding.location is not None else 1)
        )
        col_1 = _finding_column_1(finding, bundle, line_1, col_offset_fn)
        line_0 = max(0, line_1 - 1)
        col_0 = max(0, col_1 - 1)
        end_col = _finding_end_col(doc, line_0, col_0, getattr(finding, "symbol", None))
        sev_name = str(getattr(finding, "severity", "warning")).lower()
        diagnostics.append(
            {
                "range": doc.to_lsp_range(line_0, col_0, line_0, end_col),
                "severity": _SEVERITY_MAP.get(sev_name, DIAG_WARNING),
                "source": "lucille",
                "code": str(getattr(finding, "rule", "lint")),
                "message": str(getattr(finding, "message", "")),
            }
        )
    return diagnostics


def _finding_column_1(
    finding: Any,
    bundle: CobolAnalysis,
    line_1: int,
    col_offset_fn: Callable[[str, int], int | None],
) -> int:
    origin_col = getattr(finding, "origin_column", None)
    if origin_col is not None:
        return int(origin_col)
    raw_col = finding.location.column if finding.location is not None else 1
    shift = col_offset_fn(bundle.source_name, line_1) or 0
    return int(raw_col) + shift


def _same_source(origin: str, source_name: str, doc_path: Path | None) -> bool:
    if origin == source_name:
        return True
    if doc_path is not None:
        try:
            return Path(origin).resolve() == doc_path.resolve()
        except OSError as exc:
            logger.debug("Path compare failed for %s: %s", origin, exc)
    return False


def _finding_end_col(
    doc: OpenDocument, line_0: int, col_0: int, symbol: str | None
) -> int:
    if line_0 < len(doc.lines):
        row = doc.lines[line_0]
        if symbol:
            idx = row.upper().find(symbol.upper(), col_0)
            if idx >= 0:
                return idx + len(symbol)
        return max(col_0 + 1, len(row.rstrip()))
    return col_0 + 1


def cobol_document_symbols(
    doc: OpenDocument, index: WorkspaceIndex
) -> list[dict[str, Any]]:
    """Return hierarchical LSP ``DocumentSymbol`` items for a COBOL file."""
    bundle = analyze_cobol(doc, index)
    if bundle.ast is None:
        return []
    if bundle.wrapped:
        return _copybook_fragment_symbols(bundle, doc, cobol_api.WRAPPER_HEAD_LINES)
    symbols: list[dict[str, Any]] = []
    for div in bundle.ast.divisions:
        div_sym = _division_symbol(div, bundle, doc, 0)
        if div_sym is not None:
            symbols.append(div_sym)
    return symbols


def _copybook_fragment_symbols(
    bundle: CobolAnalysis,
    doc: OpenDocument,
    line_offset: int,
) -> list[dict[str, Any]]:
    symbols: list[dict[str, Any]] = []
    if bundle.ast is None:
        return symbols
    for div in bundle.ast.divisions:
        for sec in div.sections:
            for item in getattr(sec, "data_items", []):
                sym = _data_item_symbol(item, bundle, doc, line_offset)
                if sym is not None:
                    symbols.append(sym)
    return symbols


def _division_symbol(
    div: cobol_ast.CobolDivision,
    bundle: CobolAnalysis,
    doc: OpenDocument,
    line_offset: int,
) -> dict[str, Any] | None:
    line = _map_to_doc_line(div.location, bundle, doc, line_offset)
    if line is None:
        return None
    children: list[dict[str, Any]] = []
    for sec in div.sections:
        if isinstance(sec, cobol_ast.CobolSection):
            sec_sym = _section_symbol(sec, bundle, doc, line_offset)
            if sec_sym is not None:
                children.append(sec_sym)
    for para in div.paragraphs:
        para_sym = _paragraph_symbol(para, bundle, doc, line_offset)
        if para_sym is not None:
            children.append(para_sym)
    rng = _line_range(doc, line)
    detail = (
        bundle.ast.program_name
        if (
            div.division_name == "IDENTIFICATION"
            and bundle.ast
            and bundle.ast.program_name
        )
        else ""
    )
    return {
        "name": f"{div.division_name} DIVISION",
        "detail": detail,
        "kind": SYM_NAMESPACE,
        "range": rng,
        "selectionRange": rng,
        "children": children,
    }


def _section_symbol(
    sec: cobol_ast.CobolSection,
    bundle: CobolAnalysis,
    doc: OpenDocument,
    line_offset: int,
) -> dict[str, Any] | None:
    line = _map_to_doc_line(sec.location, bundle, doc, line_offset)
    if line is None:
        return None
    children: list[dict[str, Any]] = []
    for para in getattr(sec, "paragraphs", []):
        para_sym = _paragraph_symbol(para, bundle, doc, line_offset)
        if para_sym is not None:
            children.append(para_sym)
    for item in getattr(sec, "data_items", []):
        item_sym = _data_item_symbol(item, bundle, doc, line_offset)
        if item_sym is not None:
            children.append(item_sym)
    rng = _line_range(doc, line)
    return {
        "name": f"{sec.section_name} SECTION",
        "kind": SYM_MODULE,
        "range": rng,
        "selectionRange": rng,
        "children": children,
    }


def _paragraph_symbol(
    para: cobol_ast.CobolParagraph,
    bundle: CobolAnalysis,
    doc: OpenDocument,
    line_offset: int,
) -> dict[str, Any] | None:
    line = _map_to_doc_line(para.location, bundle, doc, line_offset)
    if line is None:
        return None
    rng = _line_range(doc, line)
    return {
        "name": para.paragraph_name,
        "kind": SYM_FUNCTION,
        "range": rng,
        "selectionRange": rng,
    }


def _data_item_symbol(
    item: Any,
    bundle: CobolAnalysis,
    doc: OpenDocument,
    line_offset: int,
) -> dict[str, Any] | None:
    loc = getattr(item, "location", None)
    line = _map_to_doc_line(loc, bundle, doc, line_offset)
    if line is None:
        return None
    name = str(getattr(item, "name", "") or "FILLER")
    level = getattr(item, "level", None)
    pic = getattr(item, "picture", None)
    detail_parts: list[str] = []
    if level is not None:
        detail_parts.append(f"{int(level):02d}")
    if pic:
        detail_parts.append(f"PIC {pic}")
    kind = SYM_CONSTANT if level == 88 else (SYM_FIELD if pic else SYM_CLASS)
    children: list[dict[str, Any]] = []
    for child in getattr(item, "children", []):
        if isinstance(child, (cobol_ast.CobolDataItem, cobol_ast.ConditionNameItem)):
            child_sym = _data_item_symbol(child, bundle, doc, line_offset)
            if child_sym is not None:
                children.append(child_sym)
    rng = _line_range(doc, line)
    result: dict[str, Any] = {
        "name": name,
        "detail": " ".join(detail_parts),
        "kind": kind,
        "range": rng,
        "selectionRange": rng,
    }
    if children:
        result["children"] = children
    return result


def _map_to_doc_line(
    loc: Any,
    bundle: CobolAnalysis,
    doc: OpenDocument,
    line_offset: int,
) -> int | None:
    if loc is None:
        return None
    expanded_line = int(loc.line)
    if bundle.source_map is not None and expanded_line in bundle.source_map:
        origin_file, origin_line = bundle.source_map[expanded_line]
        if not _same_source(origin_file, bundle.source_name, doc.path):
            return None
        line_0 = origin_line - 1
    else:
        line_0 = expanded_line - line_offset - 1
    if line_0 < 0 or line_0 >= max(1, len(doc.lines)):
        return None
    return line_0


def _line_range(doc: OpenDocument, line_0: int) -> dict[str, Any]:
    text = doc.lines[line_0] if line_0 < len(doc.lines) else ""
    stripped = text.lstrip()
    start_col = len(text) - len(stripped)
    end_col = max(start_col + 1, len(text.rstrip()))
    return doc.to_lsp_range(line_0, start_col, line_0, end_col)


def _strip_quoted_literals(text: str) -> str:
    """Replace characters inside single/double quotes with spaces, keeping length."""
    out: list[str] = []
    quote: str | None = None
    i = 0
    n = len(text)
    while i < n:
        ch = text[i]
        if quote is not None:
            if ch == quote:
                if i + 1 < n and text[i + 1] == quote:
                    out.append("  ")
                    i += 2
                    continue
                quote = None
            out.append(" ")
        elif ch in ("'", '"'):
            quote = ch
            out.append(" ")
        else:
            out.append(ch)
        i += 1
    return "".join(out)


def _cobol_code_slice(row: str, is_fixed: bool) -> tuple[str, int]:
    """Return ``(code_without_comments, base_col_0)`` for a COBOL source line."""
    if is_fixed:
        if len(row) <= _FIXED_TEXT_START:
            return "", _FIXED_CODE_START
        if row[_FIXED_TEXT_START] in ("*", "/"):
            return "", _FIXED_CODE_START
        raw_code = row[_FIXED_CODE_START:_FIXED_CODE_END]
        base = _FIXED_CODE_START
    else:
        raw_code = row
        base = 0
    unquoted = _strip_quoted_literals(raw_code)
    comment_pos = unquoted.find("*>")
    if comment_pos != -1:
        raw_code = raw_code[:comment_pos]
    return raw_code, base


def _pos_in_cobol_comment_or_literal(
    row: str, py_col: int, is_fixed: bool
) -> tuple[bool, bool]:
    """Return ``(in_comment_or_margin, in_string_literal)`` at *py_col*."""
    code, base = _cobol_code_slice(row, is_fixed)
    if not code:
        return True, False
    rel = py_col - base
    if rel < 0 or rel >= len(code):
        return True, False
    unquoted = _strip_quoted_literals(code)
    return False, unquoted[rel] == " " and code[rel] != " "


def cobol_hover(
    doc: OpenDocument,
    line: int,
    character: int,
    index: WorkspaceIndex,
) -> dict[str, Any] | None:
    """Provide rich Markdown hover info at *(line, character)* in a COBOL file."""
    word_info = doc.word_at(line, character)
    if word_info is None:
        return None
    word, start, end = word_info
    row = doc.lines[line] if line < len(doc.lines) else ""
    bundle = analyze_cobol(doc, index)
    is_fixed = bundle.is_line_fixed(line)
    in_comment, in_literal = _pos_in_cobol_comment_or_literal(row, start, is_fixed)
    if in_comment:
        return None
    rng = doc.to_lsp_range(line, start, line, end)

    external_md = _hover_external_ref(row, word, start, end, is_fixed, doc.path, index)
    if external_md is not None:
        return {"contents": {"kind": "markdown", "value": external_md}, "range": rng}

    if in_literal:
        return None

    xref = _ensure_xref(bundle)
    if xref is None:
        return None

    entries = _find_xref_entries(xref, word.upper(), bundle, doc, line, row, end)
    if not entries:
        return None

    lines = _format_entry_hover(entries[0], bundle)
    return {
        "contents": {"kind": "markdown", "value": "\n\n".join(lines)},
        "range": rng,
    }


def _match_cobol_external(
    pattern: re.Pattern[str],
    row: str,
    word: str,
    start: int,
    end: int,
    is_fixed: bool,
) -> bool:
    code, base = _cobol_code_slice(row, is_fixed)
    if not code:
        return False
    unquoted = _strip_quoted_literals(code)
    upper = word.upper()
    for match in pattern.finditer(code):
        if match.group(1).upper() != upper:
            continue
        if unquoted[match.start()] == " ":
            continue
        g_start = base + match.start(1)
        g_end = base + match.end(1)
        if g_start <= start and end <= g_end:
            return True
    return False


def _hover_external_ref(
    row: str,
    word: str,
    start: int,
    end: int,
    is_fixed: bool,
    doc_path: Path | None,
    index: WorkspaceIndex,
) -> str | None:
    if _match_cobol_external(_COPY_LINE_RE, row, word, start, end, is_fixed):
        resolved = index.resolve_copybook(word, doc_path)
        if resolved is not None:
            return f"**Copybook** `{word.upper()}`\n\nFile: `{resolved}`"
        return f"**Copybook** `{word.upper()}` *(not found in copybook path)*"
    if _match_cobol_external(_CALL_LINE_RE, row, word, start, end, is_fixed):
        resolved = index.resolve_program(word, doc_path)
        if resolved is not None:
            return f"**Program** `{word.upper()}`\n\nFile: `{resolved}`"
        return f"**External Program** `{word.upper()}`"
    return None


def _format_entry_hover(entry: Any, bundle: CobolAnalysis) -> list[str]:
    parts: list[str] = []
    kind_label = str(entry.kind).replace("-", " ").title()
    header = f"**{kind_label}** `{entry.qualified_name or entry.name}`"
    if entry.section:
        header += f"  *(in {entry.section})*"
    parts.append(header)

    if entry.kind in ("data-item", "condition-name"):
        layout = _lookup_data_item(bundle, entry)
        if layout is not None:
            parts.append(_format_data_layout(layout))
    elif entry.kind in ("paragraph", "section"):
        comp = _ensure_complexity(bundle).get(entry.name.upper())
        if comp is not None:
            parts.append(
                f"Complexity: **{comp.get('cyclomatic_complexity')}** ({comp.get('rating')}) · "
                f"Statements: {comp.get('statement_count')} · "
                f"Fan-in: {comp.get('fan_in')} · Fan-out: {comp.get('fan_out')}"
            )

    parts.append(_format_xref_summary(entry))
    return parts


def _format_data_layout(layout: dict[str, Any]) -> str:
    bits: list[str] = []
    level = layout.get("level")
    if level is not None:
        bits.append(f"Level `{int(level):02d}`")
    if layout.get("picture"):
        bits.append(f"`PIC {layout['picture']}`")
    if layout.get("usage"):
        bits.append(f"`USAGE {layout['usage']}`")
    offset = layout.get("byte_offset")
    length = layout.get("byte_length")
    if offset is not None and length is not None:
        bits.append(f"Offset `{offset}` · Length `{length}` byte(s)")
    elif length is not None:
        bits.append(f"Length `{length}` byte(s)")
    if layout.get("occurs"):
        bits.append(f"`OCCURS {layout['occurs']}`")
    redef = layout.get("redefines_chain")
    if redef:
        bits.append(f"`REDEFINES {' -> '.join(str(r) for r in redef)}`")
    return " · ".join(bits)


def _format_xref_summary(entry: Any) -> str:
    refs = list(getattr(entry, "references", []))
    if not refs:
        return "References: `0`"
    role_counts: dict[str, int] = {}
    for ref in refs:
        role = str(getattr(ref, "role", "reference"))
        role_counts[role] = role_counts.get(role, 0) + 1
    breakdown = ", ".join(
        f"{count} {role}" for role, count in sorted(role_counts.items())
    )
    return f"References: `{len(refs)}` ({breakdown})"


def cobol_definition(
    doc: OpenDocument,
    line: int,
    character: int,
    index: WorkspaceIndex,
) -> list[dict[str, Any]]:
    """Resolve go-to-definition for COPY, CALL, data items, paragraphs, and files."""
    word_info = doc.word_at(line, character)
    if word_info is None:
        return []
    word, start, end = word_info
    row = doc.lines[line] if line < len(doc.lines) else ""
    bundle = analyze_cobol(doc, index)
    is_fixed = bundle.is_line_fixed(line)
    in_comment, in_literal = _pos_in_cobol_comment_or_literal(row, start, is_fixed)
    if in_comment:
        return []

    ext = _external_definition(row, word, start, end, is_fixed, doc.path, index)
    if ext is not None:
        return [ext]

    if in_literal:
        return []

    xref = _ensure_xref(bundle)
    if xref is None:
        return []

    entries = _find_xref_entries(xref, word.upper(), bundle, doc, line, row, end)
    locations: list[dict[str, Any]] = []
    for entry in entries:
        if entry.definition is None:
            continue
        loc = _source_loc_to_lsp(entry.definition, entry.name, bundle, doc)
        if loc is not None:
            locations.append(loc)
    return locations


def _external_definition(
    row: str,
    word: str,
    start: int,
    end: int,
    is_fixed: bool,
    doc_path: Path | None,
    index: WorkspaceIndex,
) -> dict[str, Any] | None:
    if _match_cobol_external(_COPY_LINE_RE, row, word, start, end, is_fixed):
        target = index.resolve_copybook(word, doc_path)
        if target is not None:
            return lsp_location(path_to_uri(target), lsp_range(0, 0, 0, 0))
    if _match_cobol_external(_CALL_LINE_RE, row, word, start, end, is_fixed):
        target = index.resolve_program(word, doc_path)
        if target is not None:
            return lsp_location(path_to_uri(target), lsp_range(0, 0, 0, 0))
    return None


def cobol_references(
    doc: OpenDocument,
    line: int,
    character: int,
    include_declaration: bool,
    index: WorkspaceIndex,
) -> list[dict[str, Any]]:
    """Return all LSP ``Location`` references to the COBOL symbol under cursor."""
    word_info = doc.word_at(line, character)
    if word_info is None:
        return []
    word, start, end = word_info
    row = doc.lines[line] if line < len(doc.lines) else ""
    bundle = analyze_cobol(doc, index)
    in_comment, in_literal = _pos_in_cobol_comment_or_literal(
        row, start, bundle.is_line_fixed(line)
    )
    if in_comment or in_literal:
        return []

    xref = _ensure_xref(bundle)
    if xref is None:
        return []

    entries = _find_xref_entries(xref, word.upper(), bundle, doc, line, row, end)
    locations: list[dict[str, Any]] = []
    seen: set[tuple[str, int, int, int]] = set()
    for entry in entries:
        if include_declaration and entry.definition is not None:
            _append_unique_loc(
                locations,
                seen,
                _source_loc_to_lsp(entry.definition, entry.name, bundle, doc),
            )
        for ref in entry.references:
            for loc in _ref_locs_to_lsp(ref.location, entry.name, bundle, doc):
                _append_unique_loc(locations, seen, loc)
    return locations


def _append_unique_loc(
    locations: list[dict[str, Any]],
    seen: set[tuple[str, int, int, int]],
    loc: dict[str, Any] | None,
) -> None:
    if loc is None:
        return
    key = (
        str(loc["uri"]),
        int(loc["range"]["start"]["line"]),
        int(loc["range"]["start"]["character"]),
        int(loc["range"]["end"]["character"]),
    )
    if key not in seen:
        seen.add(key)
        locations.append(loc)


def _ref_locs_to_lsp(
    loc: Any,
    symbol: str,
    bundle: CobolAnalysis,
    doc: OpenDocument,
) -> list[dict[str, Any]]:
    """Map one XREF reference location to all matching occurrences on its line."""
    if loc is None:
        return []
    expanded_line = int(loc.line)
    if bundle.source_map is not None and expanded_line in bundle.source_map:
        origin_file, origin_line = bundle.source_map[expanded_line]
        target_line = max(0, origin_line - 1)
        if not _same_source(origin_file, bundle.source_name, doc.path):
            origin_path = Path(origin_file)
            if origin_path.exists():
                return [
                    lsp_location(
                        path_to_uri(origin_path),
                        lsp_range(target_line, 0, target_line, len(symbol)),
                    )
                ]
            return []
    else:
        offset = cobol_api.WRAPPER_HEAD_LINES if bundle.wrapped else 0
        target_line = max(0, expanded_line - offset - 1)

    spans = _symbol_spans_on_line(doc, target_line, symbol, bundle)
    if spans:
        return [
            lsp_location(doc.uri, doc.to_lsp_range(target_line, s, target_line, e))
            for s, e in spans
        ]
    fallback = _source_loc_to_lsp(loc, symbol, bundle, doc)
    return [fallback] if fallback is not None else []


def _source_loc_to_lsp(
    loc: Any,
    symbol: str,
    bundle: CobolAnalysis,
    doc: OpenDocument,
) -> dict[str, Any] | None:
    if loc is None:
        return None
    expanded_line = int(loc.line)
    raw_col = getattr(loc, "column", None)
    if bundle.source_map is not None and expanded_line in bundle.source_map:
        origin_file, origin_line = bundle.source_map[expanded_line]
        target_line = max(0, origin_line - 1)
        if _same_source(origin_file, bundle.source_name, doc.path):
            col_hint = _col_hint_0(raw_col, bundle, target_line)
            return lsp_location(
                doc.uri,
                _symbol_range_on_line(
                    doc, target_line, symbol, bundle, col_hint_0=col_hint
                ),
            )
        origin_path = Path(origin_file)
        if origin_path.exists():
            return lsp_location(
                path_to_uri(origin_path),
                lsp_range(target_line, 0, target_line, len(symbol)),
            )
        return None

    offset = cobol_api.WRAPPER_HEAD_LINES if bundle.wrapped else 0
    target_line = max(0, expanded_line - offset - 1)
    col_hint = _col_hint_0(raw_col, bundle, target_line)
    return lsp_location(
        doc.uri,
        _symbol_range_on_line(doc, target_line, symbol, bundle, col_hint_0=col_hint),
    )


def _col_hint_0(raw_col: Any, bundle: CobolAnalysis, line_0: int) -> int | None:
    if not isinstance(raw_col, int) or raw_col <= 0:
        return None
    shift = (
        cobol_api.fixed_format_column_offset(True, True)
        if bundle.is_line_fixed(line_0)
        else 0
    )
    return max(0, raw_col + shift - 1)


def _symbol_spans_on_line(
    doc: OpenDocument,
    line_0: int,
    symbol: str,
    bundle: CobolAnalysis,
) -> list[tuple[int, int]]:
    if not (0 <= line_0 < len(doc.lines)):
        return []
    row = doc.lines[line_0]
    code, base = _cobol_code_slice(row, bundle.is_line_fixed(line_0))
    if not code:
        return []
    unquoted = _strip_quoted_literals(code)
    pattern = re.compile(
        rf"(?<![A-Za-z0-9_-]){re.escape(symbol)}(?![A-Za-z0-9_-])",
        re.IGNORECASE,
    )
    return [(base + m.start(), base + m.end()) for m in pattern.finditer(unquoted)]


def _symbol_range_on_line(
    doc: OpenDocument,
    line_0: int,
    symbol: str,
    bundle: CobolAnalysis,
    *,
    col_hint_0: int | None = None,
) -> dict[str, Any]:
    spans = _symbol_spans_on_line(doc, line_0, symbol, bundle)
    if spans:
        chosen = (
            min(spans, key=lambda span: abs(span[0] - col_hint_0))
            if col_hint_0 is not None
            else spans[0]
        )
        return doc.to_lsp_range(line_0, chosen[0], line_0, chosen[1])
    start = col_hint_0 if col_hint_0 is not None else 0
    return doc.to_lsp_range(line_0, start, line_0, start + len(symbol))


def cobol_code_lenses(doc: OpenDocument, index: WorkspaceIndex) -> list[dict[str, Any]]:
    """Return LSP ``CodeLens`` items above paragraphs and sections."""
    bundle = analyze_cobol(doc, index)
    if bundle.ast is None or bundle.wrapped:
        return []
    xref = _ensure_xref(bundle)
    if xref is None:
        return []
    comp_map = _ensure_complexity(bundle)

    lenses: list[dict[str, Any]] = []
    for entry in xref.entries:
        if entry.kind not in ("paragraph", "section") or entry.definition is None:
            continue
        line_0 = _map_to_doc_line(entry.definition, bundle, doc, 0)
        if line_0 is None:
            continue
        ref_count = len(entry.references)
        comp = comp_map.get(entry.name.upper())
        label = f"{ref_count} reference{'s' if ref_count != 1 else ''}"
        if comp is not None and int(comp.get("cyclomatic_complexity", 1)) > 1:
            label += f" · complexity {comp['cyclomatic_complexity']}"
        col_hint = _col_hint_0(
            getattr(entry.definition, "column", None), bundle, line_0
        )
        rng = _symbol_range_on_line(
            doc, line_0, entry.name, bundle, col_hint_0=col_hint
        )
        lenses.append(
            {
                "range": rng,
                "command": {
                    "title": label,
                    "command": "lucille.showReferences",
                    "arguments": [doc.uri, rng["start"]],
                },
            }
        )
    return lenses


def cobol_completions(
    doc: OpenDocument,
    line: int,
    character: int,
    index: WorkspaceIndex,
) -> list[dict[str, Any]]:
    """Return COBOL identifier and keyword completions."""
    prefix = ""
    word_info = doc.word_at(line, character)
    if word_info is not None:
        prefix = word_info[0].upper()

    items: list[dict[str, Any]] = []
    seen: set[str] = set()
    bundle = analyze_cobol(doc, index)
    xref = _ensure_xref(bundle)
    if xref is not None:
        data_map = _ensure_data_items(bundle)
        for entry in xref.entries:
            upper = entry.name.upper()
            if upper in seen or (prefix and not upper.startswith(prefix)):
                continue
            seen.add(upper)
            items.append(_xref_completion_item(entry, data_map.get(upper)))

    for kw in _COBOL_KEYWORDS:
        if kw in seen or (prefix and not kw.startswith(prefix)):
            continue
        seen.add(kw)
        items.append({"label": kw, "kind": COMP_KEYWORD})
    return items


def _xref_completion_item(entry: Any, layout: dict[str, Any] | None) -> dict[str, Any]:
    kind_map = {
        "paragraph": COMP_FUNCTION,
        "section": COMP_FUNCTION,
        "condition-name": COMP_ENUM_MEMBER,
        "data-item": COMP_FIELD,
        "file": COMP_VARIABLE,
    }
    item: dict[str, Any] = {
        "label": entry.name,
        "kind": kind_map.get(entry.kind, COMP_VARIABLE),
    }
    if layout is not None and layout.get("picture"):
        item["detail"] = f"PIC {layout['picture']}"
    elif entry.section:
        item["detail"] = f"{entry.kind} ({entry.section})"
    else:
        item["detail"] = str(entry.kind)
    return item


def cobol_formatting(doc: OpenDocument, index: WorkspaceIndex) -> list[dict[str, Any]]:
    """Format a COBOL program with ``lucille.cobol.api.format_program``.

    Refuses to format (returns ``[]``) when AST-only formatting would drop or
    alter comments, compiler directives, ``COPY`` / ``EXEC SQL INCLUDE``
    statements, parser warnings, or unparsed ``SCREEN`` / ``REPORT`` clauses.
    """
    bundle = analyze_cobol(doc, index)
    if (
        bundle.ast is None
        or bundle.is_copybook
        or bundle.wrapped
        or bundle.parse_result.errors
    ):
        return []
    if _has_lossy_formatting_content(doc, bundle):
        return []
    style: Literal["fixed", "free"] = "fixed" if bundle.is_fixed else "free"
    try:
        formatted = cobol_api.format_program(
            bundle.ast, cobol_api.FormatOptions(style=style)
        )
    except Exception as exc:
        logger.debug(
            "format_program failed for %s: %s", bundle.source_name, exc, exc_info=True
        )
        return []
    if formatted == doc.text:
        return []
    return [
        {
            "range": _full_document_range(doc),
            "newText": formatted,
        }
    ]


def _full_document_range(doc: OpenDocument) -> dict[str, Any]:
    if not doc.text:
        return lsp_range(0, 0, 0, 0)
    if doc.text.endswith(("\n", "\r")):
        return lsp_range(0, 0, len(doc.lines), 0)
    last_line = max(0, len(doc.lines) - 1)
    last_col = len(doc.lines[last_line]) if doc.lines else 0
    return doc.to_lsp_range(0, 0, last_line, last_col)


def _has_lossy_formatting_content(doc: OpenDocument, bundle: CobolAnalysis) -> bool:
    if _source_has_lossy_constructs(doc.text, is_fixed=bundle.is_fixed):
        return True
    if getattr(bundle.parse_result, "copybook_dependencies", None):
        return True
    warnings = [
        str(w)
        for w in getattr(bundle.parse_result, "warnings", None) or []
        if not str(w).startswith("Compilation unit contains ")
    ]
    if warnings:
        return True
    if bundle.source_map is not None and any(
        not _same_source(origin_file, bundle.source_name, doc.path)
        for origin_file, _ in bundle.source_map.values()
    ):
        return True
    return bundle.ast is not None and _ast_has_lossy_constructs(bundle.ast)


def _source_has_lossy_constructs(text: str, *, is_fixed: bool) -> bool:
    code_chunks: list[str] = []
    for line in split_source_lines(text):
        stripped_full = line.strip()
        if _STAR_DIRECTIVE_RE.match(stripped_full):
            return True
        if is_fixed and len(line) >= _FIXED_CODE_START:
            ind = line[_FIXED_TEXT_START]
            if ind in ("*", "/", "D", "d"):
                return True
            code = line[_FIXED_CODE_START:_FIXED_CODE_END]
        else:
            code = line
        unquoted = _strip_quoted_literals(code)
        if "*>" in unquoted:
            return True
        if _DIRECTIVE_LINE_RE.match(code.strip()) or _DIRECTIVE_LINE_RE.match(
            stripped_full
        ):
            return True
        if unquoted:
            code_chunks.append(unquoted)
    blob = " ".join(code_chunks)
    return bool(_COPY_WORD_RE.search(blob) or _EXEC_SQL_INCLUDE_RE.search(blob))


def _ast_has_lossy_constructs(root: cobol_ast.CobolProgram) -> bool:
    for unit in _iter_all_units(root):
        if (
            _unit_has_lossy_sections(unit)
            or _unit_has_copy_node(unit)
            or _unit_has_ambiguous_next_sentence(unit)
        ):
            return True
    return False


def _unit_has_ambiguous_next_sentence(unit: cobol_ast.CobolProgram) -> bool:
    proc = unit.procedure_division
    if proc is None:
        return False
    paragraphs = list(proc.paragraphs)
    for sec in proc.sections:
        paragraphs.extend(getattr(sec, "paragraphs", []))
    for para in paragraphs:
        stmts = para.statements
        for idx, stmt in enumerate(stmts):
            if idx < len(stmts) - 2 and _starts_open_next_sentence(stmt):
                return True
    return False


def _starts_open_next_sentence(stmt: Any) -> bool:
    if isinstance(stmt, cobol_ast.NextSentenceStatement):
        return False
    if not _contains_next_sentence(stmt):
        return False
    if isinstance(stmt, cobol_ast.IfStatement):
        return bool(stmt.ended_by_end_if and not stmt.period_after_end_if)
    return True


def _contains_next_sentence(node: Any) -> bool:
    stack: list[Any] = [node]
    while stack:
        current = stack.pop()
        if isinstance(current, cobol_ast.NextSentenceStatement):
            return True
        stack.extend(getattr(current, "children", []))
    return False


def _iter_all_units(root: cobol_ast.CobolProgram) -> list[cobol_ast.CobolProgram]:
    units: list[cobol_ast.CobolProgram] = []
    seen: set[int] = set()
    stack: list[cobol_ast.CobolProgram] = [root]
    while stack:
        unit = stack.pop()
        if id(unit) in seen:
            continue
        seen.add(id(unit))
        units.append(unit)
        stack.extend(reversed(unit.contained_programs))
    return units


def _unit_has_lossy_sections(unit: cobol_ast.CobolProgram) -> bool:
    data_div = unit.data_division
    if data_div is None:
        return False
    sections = getattr(data_div, "_sections", {})
    if "SCREEN" in sections:
        return True
    rpt = sections.get("REPORT")
    if rpt is not None and any(
        isinstance(c.get_metadata("rd_clauses"), dict)
        and bool(c.get_metadata("rd_clauses").get("raw"))
        for c in getattr(rpt, "children", [])
        if hasattr(c, "get_metadata")
    ):
        return True
    return False


def _unit_has_copy_node(unit: cobol_ast.CobolProgram) -> bool:
    for div in unit.divisions:
        if any(
            isinstance(c, cobol_ast.CopyStatement) for c in getattr(div, "children", [])
        ):
            return True
        for sec in div.sections:
            if any(
                isinstance(c, cobol_ast.CopyStatement)
                for c in getattr(sec, "children", [])
            ):
                return True
            for para in getattr(sec, "paragraphs", []):
                if any(isinstance(s, cobol_ast.CopyStatement) for s in para.statements):
                    return True
        for para in div.paragraphs:
            if any(isinstance(s, cobol_ast.CopyStatement) for s in para.statements):
                return True
    return False


def cobol_prepare_rename(
    doc: OpenDocument,
    line: int,
    character: int,
    index: WorkspaceIndex,
) -> dict[str, Any] | None:
    """Validate whether the COBOL symbol under cursor can be safely renamed."""
    word_info = doc.word_at(line, character)
    if word_info is None:
        return None
    word, start, end = word_info
    row = doc.lines[line] if line < len(doc.lines) else ""
    bundle = analyze_cobol(doc, index)
    if bundle.ast is None or bundle.wrapped:
        return None
    in_comment, in_literal = _pos_in_cobol_comment_or_literal(
        row, start, bundle.is_line_fixed(line)
    )
    if in_comment or in_literal:
        return None
    xref = _ensure_xref(bundle)
    if xref is None:
        return None
    declared = [
        e
        for e in xref.entries
        if e.name.upper() == word.upper() and e.definition is not None
    ]
    if len(declared) != 1:
        return None
    if _entry_touches_external_file(declared[0], bundle, doc):
        return None
    return {
        "range": doc.to_lsp_range(line, start, line, end),
        "placeholder": word,
    }


def _entry_touches_external_file(
    entry: Any, bundle: CobolAnalysis, doc: OpenDocument
) -> bool:
    if not bundle.source_map:
        return False
    locs = [entry.definition] if entry.definition is not None else []
    locs.extend(ref.location for ref in entry.references if ref.location is not None)
    for loc in locs:
        origin = bundle.source_map.get(int(loc.line))
        if origin is not None and not _same_source(
            origin[0], bundle.source_name, doc.path
        ):
            return True
    return False


def cobol_rename(
    doc: OpenDocument,
    line: int,
    character: int,
    new_name: str,
    index: WorkspaceIndex,
) -> tuple[dict[str, Any] | None, str | None]:
    """Compute an LSP ``WorkspaceEdit`` via ``lucille.cobol.api.plan_rename``.

    Returns ``(workspace_edit, error_message)``.
    """
    word_info = doc.word_at(line, character)
    if word_info is None:
        return None, "No COBOL symbol under cursor."
    old_name, start, _end = word_info
    row = doc.lines[line] if line < len(doc.lines) else ""
    bundle = analyze_cobol(doc, index)
    if bundle.wrapped:
        return None, "Cannot rename inside a wrapped copybook fragment."
    if bundle.ast is None:
        return None, "Cannot rename: document failed to parse."
    in_comment, in_literal = _pos_in_cobol_comment_or_literal(
        row, start, bundle.is_line_fixed(line)
    )
    if in_comment or in_literal:
        return None, "No COBOL symbol under cursor."

    plan = cobol_api.plan_rename(
        doc.text,
        bundle.ast,
        old_name,
        new_name,
        source_map=bundle.source_map,
        source_file=bundle.source_name,
    )
    if plan.errors:
        return None, "; ".join(plan.errors)

    edits = _rename_plan_to_lsp_edits(doc, plan)
    return {"changes": {doc.uri: edits}}, None


def _rename_plan_to_lsp_edits(
    doc: OpenDocument, plan: cobol_api.RenamePlan
) -> list[dict[str, Any]]:
    updated_text = cobol_api.apply_rename(doc.text, plan)
    new_lines = split_source_lines(updated_text)
    by_line: dict[int, list[cobol_api.RenameEdit]] = {}
    for edit in plan.edits:
        by_line.setdefault(edit.line, []).append(edit)

    lsp_edits: list[dict[str, Any]] = []
    for line_1 in sorted(by_line):
        line_0 = line_1 - 1
        old_line = doc.lines[line_0] if line_0 < len(doc.lines) else ""
        has_id_area = (
            plan.fixed_format
            and len(old_line) > _FIXED_CODE_END
            and bool(old_line[_FIXED_CODE_END:].strip())
        )
        if has_id_area and line_0 < len(new_lines):
            lsp_edits.append(
                {
                    "range": doc.to_lsp_range(
                        line_0, _FIXED_TEXT_START, line_0, _FIXED_CODE_END
                    ),
                    "newText": new_lines[line_0][_FIXED_TEXT_START:_FIXED_CODE_END],
                }
            )
            continue
        for edit in by_line[line_1]:
            lsp_edits.append(
                {
                    "range": doc.to_lsp_range(
                        line_0,
                        edit.start_col - 1,
                        line_0,
                        edit.end_col - 1,
                    ),
                    "newText": edit.new_text,
                }
            )
    return lsp_edits


def _lookup_data_item(bundle: CobolAnalysis, entry: Any) -> dict[str, Any] | None:
    data_map = _ensure_data_items(bundle)
    qname = str(getattr(entry, "qualified_name", "") or "").strip().upper()
    if qname:
        direct = data_map.get(qname)
        if direct is not None:
            return direct
        parts = [p.strip() for p in re.split(r"\s+(?:OF|IN)\s+", qname) if p.strip()]
        if len(parts) > 1:
            dotted = ".".join(reversed(parts))
            hit = data_map.get(dotted)
            if hit is not None:
                return hit
    return data_map.get(str(entry.name).upper())


def _entry_qualifiers(entry: Any) -> set[str]:
    qname = str(getattr(entry, "qualified_name", "") or "").upper()
    if not qname:
        return set()
    tokens = re.split(r"\s+(?:OF|IN)\s+|\.", qname)
    return {tok.strip() for tok in tokens if tok.strip()}


def _find_xref_entries(
    xref: cobol_api.XrefReport,
    upper: str,
    bundle: CobolAnalysis,
    doc: OpenDocument,
    line_0: int,
    row: str,
    py_end: int,
) -> list[Any]:
    matches = [entry for entry in xref.entries if entry.name.upper() == upper]
    if len(matches) <= 1:
        return matches

    offset = cobol_api.WRAPPER_HEAD_LINES if bundle.wrapped else 0

    # 1. Exact declaration on the cursor line.
    for entry in matches:
        if _map_to_doc_line(entry.definition, bundle, doc, offset) == line_0:
            return [entry]

    # 2. Explicit OF / IN qualifier immediately after the identifier.
    qual_match = _QUALIFIER_AFTER_RE.match(row[py_end:])
    if qual_match:
        qual = qual_match.group(1).upper()
        qualified = [entry for entry in matches if qual in _entry_qualifiers(entry)]
        if qualified:
            return qualified

    # 3. Single entry referenced on the cursor line.
    ref_matches = [
        entry
        for entry in matches
        if any(
            _map_to_doc_line(ref.location, bundle, doc, offset) == line_0
            for ref in entry.references
        )
    ]
    if len(ref_matches) == 1:
        return ref_matches

    return matches
