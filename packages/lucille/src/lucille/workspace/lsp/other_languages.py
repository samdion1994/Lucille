"""JCL, PL/I, and HLASM LSP feature providers for ``lu lsp``."""

from __future__ import annotations

import logging
import re
from collections.abc import Iterator
from pathlib import Path
from typing import Any

from lucille.asm import api as asm_api
from lucille.jcl import api as jcl_api
from lucille.pl1 import api as pl1_api
from lucille.workspace.lsp.documents import (
    LANG_HLASM,
    LANG_JCL,
    LANG_PL1,
    OpenDocument,
)
from lucille.workspace.lsp.protocol import (
    DIAG_ERROR,
    DIAG_HINT,
    DIAG_INFO,
    DIAG_WARNING,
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

_SEVERITY_MAP: dict[str, int] = {
    "error": DIAG_ERROR,
    "warning": DIAG_WARNING,
    "info": DIAG_INFO,
    "hint": DIAG_HINT,
}

_JCL_PGM_RE = re.compile(r"\bPGM\s*=\s*([A-Za-z0-9@#$]+)", re.IGNORECASE)
_JCL_EXEC_PROC_RE = re.compile(
    r"^//[A-Za-z0-9@#$]*\s+EXEC\s+(?:PROC\s*=\s*)?(?!PGM\s*=)([A-Za-z0-9@#$]+)",
    re.IGNORECASE,
)
_PL1_INCLUDE_RE = re.compile(r"%INCLUDE\s+([A-Za-z0-9_$-]+)", re.IGNORECASE)
_PL1_CALL_RE = re.compile(r"\bCALL\s+([A-Za-z0-9_$-]+)", re.IGNORECASE)
_ASM_REF_RE = re.compile(
    r"^\S*\s+(?:COPY|CALL|LINK|XCTL|LOAD)\s+(?:EP=)?([A-Za-z0-9@#$]+)",
    re.IGNORECASE,
)


def other_diagnostics(doc: OpenDocument) -> list[dict[str, Any]]:
    """Return LSP diagnostics for JCL, PL/I, or HLASM documents."""
    if doc.language == LANG_JCL:
        return _jcl_diagnostics(doc)
    if doc.language == LANG_PL1:
        return _pl1_diagnostics(doc)
    if doc.language == LANG_HLASM:
        return _asm_diagnostics(doc)
    return []


def other_document_symbols(doc: OpenDocument) -> list[dict[str, Any]]:
    """Return LSP ``DocumentSymbol`` items for JCL, PL/I, or HLASM documents."""
    if doc.language == LANG_JCL:
        return _jcl_symbols(doc)
    if doc.language == LANG_PL1:
        return _pl1_symbols(doc)
    if doc.language == LANG_HLASM:
        return _asm_symbols(doc)
    return []


def other_hover(
    doc: OpenDocument,
    line: int,
    character: int,
    index: WorkspaceIndex,
) -> dict[str, Any] | None:
    """Return LSP hover info for JCL, PL/I, or HLASM documents."""
    if doc.language == LANG_JCL:
        return _jcl_hover(doc, line, character, index)
    return None


def other_definition(
    doc: OpenDocument,
    line: int,
    character: int,
    index: WorkspaceIndex,
) -> list[dict[str, Any]]:
    """Resolve cross-file go-to-definition for JCL, PL/I, and HLASM."""
    word_info = doc.word_at(line, character)
    if word_info is None:
        return []
    word, start, end = word_info
    row = doc.lines[line] if line < len(doc.lines) else ""
    if doc.language == LANG_JCL:
        return _jcl_definition(row, word, start, end, doc.path, index)
    if doc.language == LANG_PL1:
        return _pl1_definition(row, word, start, end, doc.path, index)
    if doc.language == LANG_HLASM:
        return _asm_definition(row, word, start, end, doc.path, index)
    return []


def _parse_jcl_cached(doc: OpenDocument) -> tuple[Any, list[Any], Exception | None]:
    cached = doc.cache.get("jcl")
    if cached is not None:
        return cached  # type: ignore[no-any-return]
    parsed: tuple[Any, list[Any], Exception | None]
    try:
        job, skipped = jcl_api.parse_jcl_recovering(doc.text)
        parsed = (job, skipped, None)
    except Exception as exc:
        logger.debug(
            "parse_jcl_recovering failed for %s: %s", doc.uri, exc, exc_info=True
        )
        parsed = (None, [], exc)
    doc.cache["jcl"] = parsed
    return parsed


def _jcl_diagnostics(doc: OpenDocument) -> list[dict[str, Any]]:
    job, skipped, fatal_error = _parse_jcl_cached(doc)
    diagnostics: list[dict[str, Any]] = []
    for item in skipped:
        raw_line = getattr(item, "line", None) or getattr(item, "line_number", 1) or 1
        line_0 = max(0, int(raw_line) - 1)
        message = (
            getattr(item, "message", None)
            or getattr(item, "error", None)
            or "JCL parse error"
        )
        diagnostics.append(
            {
                "range": _line_range(doc, line_0),
                "severity": DIAG_ERROR,
                "source": "lucille-jcl",
                "code": "JCL-PARSE",
                "message": str(message),
            }
        )
    if fatal_error is not None:
        line_1, _col_1 = _error_line_col(fatal_error)
        line_0 = max(0, line_1 - 1)
        msg = getattr(fatal_error, "message", None) or str(fatal_error)
        diagnostics.append(
            {
                "range": _line_range(doc, line_0),
                "severity": DIAG_ERROR,
                "source": "lucille-jcl",
                "code": "JCL-PARSE",
                "message": str(msg),
            }
        )
    if job is None:
        return diagnostics
    try:
        findings = jcl_api.lint_job(job, source=doc.text)
    except Exception as exc:
        logger.debug("lint_job failed for %s: %s", doc.uri, exc, exc_info=True)
        return diagnostics

    for finding in findings:
        line_0 = max(0, int(getattr(finding, "line_number", 1) or 1) - 1)
        sev_raw = getattr(finding, "severity", None)
        sev_key = str(getattr(sev_raw, "value", sev_raw or "warning")).lower()
        diagnostics.append(
            {
                "range": _line_range(doc, line_0),
                "severity": _SEVERITY_MAP.get(sev_key, DIAG_WARNING),
                "source": "lucille-jcl",
                "code": str(getattr(finding, "error_code", "JCL-LINT")),
                "message": str(getattr(finding, "message", "")),
            }
        )
    return diagnostics


def _jcl_symbols(doc: OpenDocument) -> list[dict[str, Any]]:
    job, _, _ = _parse_jcl_cached(doc)
    if job is None:
        return []
    step_symbols = _jcl_step_symbols(getattr(job, "steps", []), doc)
    job_name = getattr(job, "name", None)
    if not job_name:
        return step_symbols
    job_line = max(0, int(getattr(job, "line_number", 1) or 1) - 1)
    rng = _line_range(doc, job_line)
    return [
        {
            "name": str(job_name),
            "detail": "JOB",
            "kind": SYM_NAMESPACE,
            "range": rng,
            "selectionRange": rng,
            "children": step_symbols,
        }
    ]


def _jcl_step_symbols(items: list[Any], doc: OpenDocument) -> list[dict[str, Any]]:
    symbols: list[dict[str, Any]] = []
    for item in items:
        if isinstance(item, jcl_api.ConditionalBlock):
            symbols.append(_jcl_conditional_symbol(item, doc))
            continue
        step_line = max(0, int(getattr(item, "line_number", 1) or 1) - 1)
        dd_children = _jcl_dd_symbols(item, doc)
        target = (
            getattr(item, "program", None) or getattr(item, "procedure", None) or ""
        )
        kind_prefix = "PGM=" if getattr(item, "program", None) else "PROC="
        detail = f"{kind_prefix}{target}" if target else ""
        rng = _line_range(doc, step_line)
        symbols.append(
            {
                "name": str(getattr(item, "name", None) or "(step)"),
                "detail": detail,
                "kind": SYM_FUNCTION,
                "range": rng,
                "selectionRange": rng,
                "children": dd_children,
            }
        )
    return symbols


def _jcl_conditional_symbol(block: Any, doc: OpenDocument) -> dict[str, Any]:
    line_0 = max(0, int(getattr(block, "line_number", 1) or 1) - 1)
    rng = _line_range(doc, line_0)
    children = _jcl_step_symbols(getattr(block, "then_steps", []), doc)
    children.extend(_jcl_step_symbols(getattr(block, "else_steps", []), doc))
    cond = str(getattr(block, "condition", "") or "").strip()
    return {
        "name": f"IF {cond}" if cond else "IF",
        "detail": "IF/THEN",
        "kind": SYM_MODULE,
        "range": rng,
        "selectionRange": rng,
        "children": children,
    }


def _iter_jcl_steps(items: list[Any]) -> Iterator[Any]:
    for item in items:
        if isinstance(item, jcl_api.ConditionalBlock):
            yield from _iter_jcl_steps(item.then_steps)
            yield from _iter_jcl_steps(item.else_steps)
        else:
            yield item


def _jcl_dd_symbols(step: Any, doc: OpenDocument) -> list[dict[str, Any]]:
    dd_children: list[dict[str, Any]] = []
    for dd in getattr(step, "dd_statements", []):
        dd_line = max(0, int(getattr(dd, "line_number", 1) or 1) - 1)
        dsn = getattr(dd, "dataset_name", None) or ""
        rng = _line_range(doc, dd_line)
        dd_children.append(
            {
                "name": str(getattr(dd, "name", None) or "DD"),
                "detail": str(dsn),
                "kind": SYM_FIELD,
                "range": rng,
                "selectionRange": rng,
            }
        )
    return dd_children


def _jcl_hover(
    doc: OpenDocument,
    line: int,
    character: int,
    index: WorkspaceIndex,
) -> dict[str, Any] | None:
    word_info = doc.word_at(line, character)
    if word_info is None:
        return None
    word, start, end = word_info
    row = doc.lines[line] if line < len(doc.lines) else ""
    if not _is_jcl_code_line(row):
        return None
    rng = doc.to_lsp_range(line, start, line, end)
    code = _mask_single_quoted(row[:71])
    if _match_group_covers(_JCL_PGM_RE, code, start, end, word):
        resolved = index.resolve_program(word, doc.path)
        text = (
            f"**JCL EXEC Program** `{word.upper()}`\n\nFile: `{resolved}`"
            if resolved is not None
            else f"**JCL EXEC Program** `{word.upper()}`"
        )
        return {"contents": {"kind": "markdown", "value": text}, "range": rng}
    job, _, _ = _parse_jcl_cached(doc)
    if job is not None:
        for step in _iter_jcl_steps(getattr(job, "steps", [])):
            for dd in getattr(step, "dd_statements", []):
                if (getattr(dd, "line_number", 0) or 0) - 1 == line:
                    dsn = getattr(dd, "dataset_name", None)
                    disp = getattr(dd, "disposition", None)
                    if dsn:
                        detail = f"**DD `{dd.name}`** · `DSN={dsn}`"
                        if disp:
                            detail += f" · `DISP={disp}`"
                        return {
                            "contents": {"kind": "markdown", "value": detail},
                            "range": rng,
                        }
    return None


def _jcl_definition(
    row: str,
    word: str,
    start: int,
    end: int,
    doc_path: Path | None,
    index: WorkspaceIndex,
) -> list[dict[str, Any]]:
    if not _is_jcl_code_line(row):
        return []
    code = _mask_single_quoted(row[:71])
    if _match_group_covers(_JCL_PGM_RE, code, start, end, word):
        target = index.resolve_program(word, doc_path)
        if target is not None:
            return [lsp_location(path_to_uri(target), lsp_range(0, 0, 0, 0))]
    if _match_group_covers(_JCL_EXEC_PROC_RE, code, start, end, word):
        target = index.resolve_proc(word, doc_path)
        if target is not None:
            return [lsp_location(path_to_uri(target), lsp_range(0, 0, 0, 0))]
    return []


def _parse_pl1_cached(doc: OpenDocument) -> pl1_api.ParseResult:
    cached = doc.cache.get("pl1")
    if cached is not None:
        return cached  # type: ignore[no-any-return]
    result = pl1_api.parse_pl1(
        doc.text,
        error_recovery=pl1_api.ErrorRecoveryMode.COLLECT_ALL,
    )
    doc.cache["pl1"] = result
    return result


def _pl1_diagnostics(doc: OpenDocument) -> list[dict[str, Any]]:
    result = _parse_pl1_cached(doc)
    return _parse_errors_to_diagnostics(result.errors, doc, "lucille-pl1")


def _pl1_symbols(doc: OpenDocument) -> list[dict[str, Any]]:
    result = _parse_pl1_cached(doc)
    if result.ast is None:
        return []
    symbols: list[dict[str, Any]] = []
    for proc in getattr(result.ast, "procedures", []):
        loc = getattr(proc, "location", None)
        line_0 = max(0, (int(loc.line) - 1) if loc is not None else 0)
        rng = _line_range(doc, line_0)
        symbols.append(
            {
                "name": str(getattr(proc, "name", "PROC")),
                "detail": "ENTRY" if getattr(proc, "is_entry", False) else "PROCEDURE",
                "kind": SYM_FUNCTION,
                "range": rng,
                "selectionRange": rng,
            }
        )
    return symbols


def _pl1_definition(
    row: str,
    word: str,
    start: int,
    end: int,
    doc_path: Path | None,
    index: WorkspaceIndex,
) -> list[dict[str, Any]]:
    code = _mask_pl1_comments_and_strings(row)
    if _match_group_covers(_PL1_INCLUDE_RE, code, start, end, word):
        target = index.resolve_program(word, doc_path) or index.resolve_copybook(
            word, doc_path
        )
        if target is not None:
            return [lsp_location(path_to_uri(target), lsp_range(0, 0, 0, 0))]
    if _match_group_covers(_PL1_CALL_RE, code, start, end, word):
        target = index.resolve_program(word, doc_path)
        if target is not None:
            return [lsp_location(path_to_uri(target), lsp_range(0, 0, 0, 0))]
    return []


def _parse_asm_cached(doc: OpenDocument) -> asm_api.ParseResult:
    cached = doc.cache.get("asm")
    if cached is not None:
        return cached  # type: ignore[no-any-return]
    result = asm_api.parse_hlasm(
        doc.text,
        recovery_mode=asm_api.ErrorRecoveryMode.COLLECT_ALL,
    )
    doc.cache["asm"] = result
    return result


def _asm_diagnostics(doc: OpenDocument) -> list[dict[str, Any]]:
    result = _parse_asm_cached(doc)
    return _parse_errors_to_diagnostics(result.errors, doc, "lucille-asm")


def _asm_symbols(doc: OpenDocument) -> list[dict[str, Any]]:
    result = _parse_asm_cached(doc)
    if result.ast is None:
        return []
    symbols: list[dict[str, Any]] = []
    for child in getattr(result.ast, "children", []):
        opcode = str(getattr(child, "opcode", "") or "").upper()
        if opcode not in ("CSECT", "RSECT", "DSECT", "START", "ENTRY"):
            continue
        loc = getattr(child, "location", None)
        line_0 = max(0, (int(loc.line) - 1) if loc is not None else 0)
        rng = _line_range(doc, line_0)
        kind = SYM_MODULE if opcode in ("CSECT", "RSECT", "START") else SYM_FUNCTION
        for name in _asm_symbol_names(child, opcode):
            symbols.append(
                {
                    "name": name,
                    "detail": opcode,
                    "kind": kind,
                    "range": rng,
                    "selectionRange": rng,
                }
            )
    return symbols


def _asm_symbol_names(child: Any, opcode: str) -> list[str]:
    label = str(getattr(child, "label", None) or "").strip()
    if opcode == "ENTRY" and not label:
        operands = str(getattr(child, "operands", None) or "").strip()
        if operands:
            names = [part.strip() for part in operands.split(",") if part.strip()]
            if names:
                return names
    return [label or opcode]


def _asm_definition(
    row: str,
    word: str,
    start: int,
    end: int,
    doc_path: Path | None,
    index: WorkspaceIndex,
) -> list[dict[str, Any]]:
    if not row or row.startswith("*") or row.startswith(".*"):
        return []
    code = row[:71]
    if _match_group_covers(_ASM_REF_RE, code, start, end, word):
        target = index.resolve_program(word, doc_path)
        if target is not None:
            return [lsp_location(path_to_uri(target), lsp_range(0, 0, 0, 0))]
    return []


def _parse_errors_to_diagnostics(
    errors: list[Any], doc: OpenDocument, source: str
) -> list[dict[str, Any]]:
    diagnostics: list[dict[str, Any]] = []
    for err in errors:
        line_1, col_1 = _error_line_col(err)
        line_0 = max(0, line_1 - 1)
        col_0 = max(0, col_1 - 1)
        row = doc.lines[line_0] if line_0 < len(doc.lines) else ""
        end_col = max(col_0 + 1, len(row.rstrip()))
        diagnostics.append(
            {
                "range": doc.to_lsp_range(line_0, col_0, line_0, end_col),
                "severity": DIAG_ERROR,
                "source": source,
                "code": "parse-error",
                "message": str(getattr(err, "message", None) or err),
            }
        )
    return diagnostics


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


def _is_jcl_code_line(row: str) -> bool:
    return row.startswith("//") and not row.startswith("//*")


def _match_group_covers(
    pattern: re.Pattern[str],
    code: str,
    start: int,
    end: int,
    word: str,
) -> bool:
    upper = word.upper()
    for match in pattern.finditer(code):
        if (
            match.group(1).upper() == upper
            and match.start(1) <= start
            and end <= match.end(1)
        ):
            return True
    return False


def _mask_single_quoted(text: str) -> str:
    out: list[str] = []
    in_quote = False
    i = 0
    n = len(text)
    while i < n:
        ch = text[i]
        if in_quote:
            if ch == "'":
                if i + 1 < n and text[i + 1] == "'":
                    out.append("  ")
                    i += 2
                    continue
                in_quote = False
            out.append(" ")
        elif ch == "'":
            in_quote = True
            out.append(" ")
        else:
            out.append(ch)
        i += 1
    return "".join(out)


def _mask_pl1_comments_and_strings(text: str) -> str:
    out: list[str] = []
    i = 0
    n = len(text)
    quote: str | None = None
    in_comment = False
    while i < n:
        ch = text[i]
        if in_comment:
            if ch == "*" and i + 1 < n and text[i + 1] == "/":
                out.append("  ")
                in_comment = False
                i += 2
                continue
            out.append(" ")
        elif quote is not None:
            if ch == quote:
                quote = None
            out.append(" ")
        elif ch == "/" and i + 1 < n and text[i + 1] == "*":
            out.append("  ")
            in_comment = True
            i += 2
            continue
        elif ch in ("'", '"'):
            quote = ch
            out.append(" ")
        else:
            out.append(ch)
        i += 1
    return "".join(out)


def _line_range(doc: OpenDocument, line_0: int) -> dict[str, Any]:
    text = doc.lines[line_0] if line_0 < len(doc.lines) else ""
    end_col = max(1, len(text.rstrip()))
    return doc.to_lsp_range(line_0, 0, line_0, end_col)
