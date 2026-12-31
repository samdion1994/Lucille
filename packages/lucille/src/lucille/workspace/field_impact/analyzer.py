"""Cross-program COBOL field and record-layout impact analyzer.

Calculates exact COBOL byte lengths, 0-based record offsets, ``OCCURS`` and
``REDEFINES`` layout shifts/collisions, and traces cross-program impacts across
COBOL programs, copybooks, ``MOVE`` receivers, ``CALL ... USING`` / ``LINKAGE``
interfaces, JCL ``DCB=(LRECL=...)`` cards, DB2 DDL columns, and CICS BMS maps.
"""

from __future__ import annotations

import logging
import re
from dataclasses import dataclass, field
from pathlib import Path, PurePosixPath
from typing import Any

from lucille.core.discovery import iter_sources
from lucille.defs.api import parse_bms, parse_ddl
from lucille.workspace.floorplan import source as fp_source
from lucille.workspace.floorplan import source_extra as fp_extra

logger = logging.getLogger(__name__)

#: Valid COBOL data-item identifier pattern.
COBOL_FIELD_RE = re.compile(r"^[A-Z0-9][A-Z0-9-]*$", re.IGNORECASE)

_COBOL_PROG_EXTS = frozenset({".cbl", ".cob", ".cobol"})
_COBOL_COPY_EXTS = frozenset({".cpy", ".copy"})
_JCL_EXTS = frozenset({".jcl", ".cntl", ".prc", ".proc"})
_DDL_EXTS = frozenset({".sql", ".ddl"})
_BMS_EXTS = frozenset({".bms"})
_ALL_WORKSPACE_EXTS = (
    _COBOL_PROG_EXTS | _COBOL_COPY_EXTS | _JCL_EXTS | _DDL_EXTS | _BMS_EXTS
)

_MAX_COPY_DEPTH = 8
_COMMON_FIELD_PREFIXES = ("WS-", "LK-", "LS-", "FD-", "HV-", "DCL-", "IN-", "OUT-")

# ---- PIC / USAGE parsing patterns ----

_PIC_LEAD_RE = re.compile(r"^\s*(?:PIC|PICTURE)(?:\s+IS)?\s+", re.IGNORECASE)
_OCCURS_INLINE_RE = re.compile(
    r"\bOCCURS\s+(\d+)(?:\s+TO\s+(\d+))?(?:\s+TIMES)?\b",
    re.IGNORECASE,
)
_USAGE_INLINE_RE = re.compile(
    r"(?<![A-Z0-9-])(?:USAGE(?:\s+IS)?\s+)?"
    r"(COMP(?:-[1-5X])?|COMPUTATIONAL(?:-[1-5X])?|BINARY|PACKED-DECIMAL|"
    r"INDEX|POINTER|PROCEDURE-POINTER|FUNCTION-POINTER|DISPLAY(?:-1)?|NATIONAL)"
    r"(?![A-Z0-9-])",
    re.IGNORECASE,
)
_PIC_TOKEN_RE = re.compile(
    r"(CR|DB|[ABEGNPSUVXZ90/,.+*$-])(?:\((\d+)\))?",
    re.IGNORECASE,
)

_PACKED_USAGES = frozenset({"COMP-3", "COMPUTATIONAL-3", "PACKED-DECIMAL"})
_BINARY_USAGES = frozenset(
    {
        "COMP",
        "COMPUTATIONAL",
        "COMP-4",
        "COMPUTATIONAL-4",
        "COMP-5",
        "COMPUTATIONAL-5",
        "BINARY",
    }
)
_FLOAT_4_USAGES = frozenset({"COMP-1", "COMPUTATIONAL-1"})
_FLOAT_8_USAGES = frozenset({"COMP-2", "COMPUTATIONAL-2"})
_POINTER_USAGES = frozenset(
    {"INDEX", "POINTER", "PROCEDURE-POINTER", "FUNCTION-POINTER"}
)

# ---- COBOL structure patterns ----

_DIV_RE = re.compile(
    r"^\s*(IDENTIFICATION|ID|ENVIRONMENT|DATA|PROCEDURE)\s+DIVISION\b(.*)$",
    re.IGNORECASE,
)
_PROG_ID_RE = re.compile(
    r"(?<![A-Z0-9-])PROGRAM-ID\s*\.\s*['\"]?([A-Z0-9@#$][A-Z0-9@#$_-]*)['\"]?",
    re.IGNORECASE,
)
_SEC_RE = re.compile(r"^\s*([A-Z0-9][A-Z0-9-]*)\s+SECTION\s*\.", re.IGNORECASE)
_FD_RE = re.compile(r"^\s*(FD|SD)\s+([A-Z0-9][A-Z0-9-]*)\b", re.IGNORECASE)
_ITEM_RE = re.compile(
    r"^\s*(66|77|88|[1-4]\d|0?[1-9])(?=\s)(?:\s+([A-Z0-9][A-Z0-9-]*))?(.*)$",
    re.IGNORECASE,
)
_ITEM_CLAUSE_KWS = frozenset(
    {
        "FILLER",
        "PIC",
        "PICTURE",
        "USAGE",
        "VALUE",
        "VALUES",
        "REDEFINES",
        "OCCURS",
        "COMP",
        "COMP-1",
        "COMP-2",
        "COMP-3",
        "COMP-4",
        "COMP-5",
        "COMPUTATIONAL",
        "BINARY",
        "PACKED-DECIMAL",
        "DISPLAY",
        "NATIONAL",
        "INDEX",
        "POINTER",
        "RENAMES",
        "SIGN",
        "SYNC",
        "SYNCHRONIZED",
        "JUST",
        "JUSTIFIED",
        "BLANK",
        "EXTERNAL",
        "GLOBAL",
    }
)
_PIC_CLAUSE_RE = re.compile(
    r"(?<![A-Z0-9-])(?:PIC|PICTURE)(?:\s+IS)?\s+(\S+)", re.IGNORECASE
)
_REDEFINES_RE = re.compile(
    r"(?<![A-Z0-9-])REDEFINES\s+([A-Z0-9][A-Z0-9-]*)(?![A-Z0-9-])", re.IGNORECASE
)
_COPY_RE = re.compile(
    r"(?<![A-Z0-9-])COPY\s+['\"]?([A-Z0-9@#$][A-Z0-9@#$_-]*)['\"]?", re.IGNORECASE
)
_COPY_REPLACING_RE = re.compile(
    r"==([^=]+)==\s+BY\s+==([^=]*)==|([A-Z0-9:_-]+)\s+BY\s+([A-Z0-9:_-]+)",
    re.IGNORECASE,
)
_SQL_INCLUDE_RE = re.compile(
    r"(?<![A-Z0-9-])INCLUDE\s+['\"]?([A-Z0-9@#$][A-Z0-9@#$_-]*)['\"]?", re.IGNORECASE
)
_EXEC_START_RE = re.compile(r"(?<![A-Z0-9-])EXEC\s+(SQL|CICS)(?![A-Z0-9-])", re.I)
_END_EXEC_RE = re.compile(r"(?<![A-Z0-9-])END-EXEC(?![A-Z0-9-])", re.I)
_STR_RE = re.compile(r"'[^']*'|\"[^\"]*\"")
_PERIOD_END_RE = re.compile(r"\.(?:\s|$)")

# ---- PROCEDURE DIVISION statement patterns ----

_VERB_START_RE = re.compile(
    r"^\s*(?:MOVE|COMPUTE|ADD|SUBTRACT|MULTIPLY|DIVIDE|SET|STRING|UNSTRING|"
    r"ACCEPT|INITIALIZE|READ|WRITE|REWRITE|DELETE|CALL|IF|ELSE|END-IF|"
    r"EVALUATE|WHEN|END-EVALUATE|PERFORM|END-PERFORM|DISPLAY|INSPECT|"
    r"SEARCH|OPEN|CLOSE|GOBACK|STOP|EXIT|GO|CONTINUE|END-CALL)(?![A-Z0-9-])",
    re.IGNORECASE,
)
_MOVE_STMT_RE = re.compile(
    r"(?<![A-Z0-9-])MOVE\s+(?:(CORR|CORRESPONDING)\s+)?(.+?)"
    r"(?<![A-Z0-9-])TO(?![A-Z0-9-])\s+(.+?)$",
    re.IGNORECASE,
)
_CALL_USING_RE = re.compile(
    r"(?<![A-Z0-9-])CALL\s+['\"]([A-Z0-9@#$][A-Z0-9@#$_-]*)['\"]"
    r".*?(?<![A-Z0-9-])USING(?![A-Z0-9-])\s+(.+?)$",
    re.IGNORECASE,
)
_CALL_STOP_RE = re.compile(
    r"(?<![A-Z0-9-])(?:RETURNING|ON\s+EXCEPTION|NOT\s+ON\s+EXCEPTION|"
    r"ON\s+OVERFLOW|END-CALL)(?![A-Z0-9-])",
    re.IGNORECASE,
)
_PROC_USING_STOP_RE = re.compile(
    r"(?<![A-Z0-9-])RETURNING(?![A-Z0-9-])|\.", re.IGNORECASE
)
_SUBSCRIPT_RE = re.compile(r"\([^)]*\)")
_QUAL_OF_RE = re.compile(r"\s+(?:OF|IN)\s+[A-Z0-9][A-Z0-9-]*", re.IGNORECASE)
_IDENT_TOKEN_RE = re.compile(r"[A-Z][A-Z0-9-]*", re.IGNORECASE)
_CALL_MODIFIERS = frozenset(
    {"BY", "REFERENCE", "CONTENT", "VALUE", "ADDRESS", "LENGTH", "OF", "OMITTED"}
)
_MOVE_STOP_TOKENS = frozenset(
    {
        "END-IF",
        "END-PERFORM",
        "END-EVALUATE",
        "END-READ",
        "END-WRITE",
        "ELSE",
        "WHEN",
        "PERFORM",
        "IF",
        "MOVE",
        "CALL",
        "GO",
        "GOBACK",
        "EXIT",
        "STOP",
    }
)

# ---- JCL / DDL patterns ----

_JCL_JOB_RE = re.compile(r"^//([A-Z@#$][A-Z0-9@#$]{0,7})?\s+JOB\b", re.IGNORECASE)
_JCL_EXEC_RE = re.compile(r"^//([A-Z@#$][A-Z0-9@#$]{0,7})?\s+EXEC\b(.*)$", re.I)
_JCL_PGM_RE = re.compile(r"\bPGM=([A-Z@#$][A-Z0-9@#$]{0,7})\b", re.IGNORECASE)
_JCL_DD_RE = re.compile(
    r"^//(?:[A-Z@#$][A-Z0-9@#$]{0,7}\.)?([A-Z@#$][A-Z0-9@#$]{0,7})\s+DD\b(.*)$",
    re.IGNORECASE,
)
_JCL_DSN_RE = re.compile(r"\b(?:DSN|DSNAME)=['\"]?([^,\s'\"]+)", re.IGNORECASE)
_JCL_LRECL_RE = re.compile(r"\bLRECL\s*=\s*(\d+)\b", re.IGNORECASE)
_JCL_RECFM_RE = re.compile(r"\bRECFM\s*=\s*([A-Z]+)\b", re.IGNORECASE)

_DDL_CHAR_RE = re.compile(
    r"^\s*(?:CHARACTER\s+VARYING|VARCHAR|CHAR|CHARACTER|VARGRAPHIC|GRAPHIC)"
    r"\s*\(\s*(\d+)\s*\)",
    re.IGNORECASE,
)
_DDL_DEC_RE = re.compile(
    r"^\s*(?:DECIMAL|DEC|NUMERIC)\s*\(\s*(\d+)(?:\s*,\s*(\d+))?\s*\)",
    re.IGNORECASE,
)
_DDL_INT_RE = re.compile(r"^\s*(SMALLINT|INTEGER|INT|BIGINT)\b", re.IGNORECASE)


# ---------------------------------------------------------------------------
# 1. COBOL PIC / USAGE Byte-Size Calculator
# ---------------------------------------------------------------------------


def _extract_pic_spec_parts(pic: str, usage: str, occurs: int) -> tuple[str, str, int]:
    """Normalize a PIC/USAGE specification and extract inline usage/OCCURS."""
    text = _PIC_LEAD_RE.sub("", pic.strip()).rstrip(".").strip()
    eff_occurs = max(1, occurs)
    m_occ = _OCCURS_INLINE_RE.search(text)
    if m_occ:
        hi = int(m_occ.group(2) or m_occ.group(1))
        if eff_occurs == 1:
            eff_occurs = max(1, hi)
        text = (text[: m_occ.start()] + " " + text[m_occ.end() :]).strip()

    eff_usage = usage.strip().upper()
    if eff_usage.startswith("USAGE"):
        m_u = _USAGE_INLINE_RE.search(eff_usage)
        eff_usage = m_u.group(1).upper() if m_u else eff_usage
    m_inline_u = _USAGE_INLINE_RE.search(text)
    if m_inline_u:
        if not eff_usage:
            eff_usage = m_inline_u.group(1).upper()
        text = (text[: m_inline_u.start()] + " " + text[m_inline_u.end() :]).strip()

    pic_clean = text.strip().rstrip(".,;").upper()
    return pic_clean, eff_usage or "DISPLAY", eff_occurs


@dataclass
class _PicCounts:
    digits: int = 0
    int_digits: int = 0
    dec_digits: int = 0
    display_chars: int = 0
    display_bytes: int = 0
    signed: bool = False
    has_x: bool = False
    has_a: bool = False
    has_edit: bool = False
    seen_v: bool = False
    valid: bool = True


def _apply_pic_symbol(counts: _PicCounts, sym: str, repeat: int) -> None:
    if sym == "S":
        counts.signed = True
    elif sym == "V":
        counts.seen_v = True
    elif sym == "P":
        counts.digits += repeat
        if counts.seen_v:
            counts.dec_digits += repeat
        else:
            counts.int_digits += repeat
    elif sym == "9":
        counts.digits += repeat
        counts.display_chars += repeat
        counts.display_bytes += repeat
        if counts.seen_v:
            counts.dec_digits += repeat
        else:
            counts.int_digits += repeat
    elif sym in ("CR", "DB"):
        counts.has_edit = True
        counts.display_chars += 2 * repeat
        counts.display_bytes += 2 * repeat
    elif sym in ("N", "G"):
        counts.has_x = True
        counts.display_chars += repeat
        counts.display_bytes += 2 * repeat
    else:
        _apply_non_digit_symbol(counts, sym, repeat)


def _apply_non_digit_symbol(counts: _PicCounts, sym: str, repeat: int) -> None:
    counts.display_chars += repeat
    counts.display_bytes += repeat
    if sym in ("X", "U"):
        counts.has_x = True
    elif sym == "A":
        counts.has_a = True
    else:
        counts.has_edit = True


def _expand_pic_symbols(pic_clean: str) -> _PicCounts:
    counts = _PicCounts()
    if not pic_clean:
        counts.valid = False
        return counts
    pos = 0
    length = len(pic_clean)
    while pos < length:
        m = _PIC_TOKEN_RE.match(pic_clean, pos)
        if m is None:
            counts.valid = False
            return counts
        sym = m.group(1).upper()
        repeat = int(m.group(2)) if m.group(2) else 1
        if repeat < 1:
            counts.valid = False
            return counts
        _apply_pic_symbol(counts, sym, repeat)
        pos = m.end()
    return counts


def _binary_bytes(digits: int) -> int:
    if digits <= 4:
        return 2
    if digits <= 9:
        return 4
    if digits <= 18:
        return 8
    return 16


def _compute_usage_bytes(counts: _PicCounts, usage: str) -> tuple[int, str]:
    if usage in _FLOAT_4_USAGES:
        return 4, "float"
    if usage in _FLOAT_8_USAGES:
        return 8, "float"
    if usage in _POINTER_USAGES:
        return 4, "pointer"
    if not counts.valid:
        return 0, "unknown"
    if usage in _PACKED_USAGES:
        return (counts.digits // 2) + 1, "numeric"
    if usage in _BINARY_USAGES:
        return _binary_bytes(counts.digits), "numeric"
    if usage == "NATIONAL":
        return counts.display_chars * 2, _classify_display_category(counts)
    return counts.display_bytes, _classify_display_category(counts)


def _classify_display_category(counts: _PicCounts) -> str:
    if counts.has_x:
        return "alphanumeric"
    if counts.has_a and not counts.digits and not counts.has_edit:
        return "alphabetic"
    if counts.has_edit:
        return "numeric-edited"
    if counts.digits > 0:
        return "numeric"
    return "unknown"


def parse_pic_size(pic: str, usage: str = "", *, occurs: int = 1) -> dict[str, Any]:
    """Calculate COBOL byte length and digit metadata for *pic* and *usage*.

    Accepts standalone PIC strings (``"X(10)"``, ``"9(5)V99"``, ``"XXX"``),
    combined specs (``"S9(9)V99 COMP-3"``), optional ``PIC`` prefix, explicit
    *usage* (``"COMP-3"``, ``"COMP"``, ``"BINARY"``, ``"PACKED-DECIMAL"``),
    and ``OCCURS`` multipliers.
    """
    pic_clean, eff_usage, eff_occurs = _extract_pic_spec_parts(pic, usage, occurs)
    fixed_usage = eff_usage in (_FLOAT_4_USAGES | _FLOAT_8_USAGES | _POINTER_USAGES)
    counts = _expand_pic_symbols(pic_clean) if pic_clean else _PicCounts(valid=False)
    is_valid = fixed_usage or (counts.valid and counts.display_bytes > 0)
    if fixed_usage:
        elem_bytes, category = _compute_usage_bytes(counts, eff_usage)
        display_len = elem_bytes
    elif is_valid:
        elem_bytes, category = _compute_usage_bytes(counts, eff_usage)
        display_len = (
            counts.digits
            if eff_usage in (_PACKED_USAGES | _BINARY_USAGES)
            else counts.display_chars
        )
    else:
        elem_bytes, category, display_len = 0, "unknown", 0

    return {
        "pic": pic_clean,
        "usage": eff_usage,
        "bytes": elem_bytes * eff_occurs,
        "elementBytes": elem_bytes,
        "occurs": eff_occurs,
        "digits": counts.digits,
        "integerDigits": counts.int_digits,
        "decimalDigits": counts.dec_digits,
        "signed": counts.signed,
        "category": category,
        "displayLength": display_len,
        "valid": is_valid,
    }


# ---------------------------------------------------------------------------
# 2. COBOL Data-Item Tree & Exact Record-Layout Offset Engine
# ---------------------------------------------------------------------------


@dataclass
class _DataItem:
    level: int
    name: str
    pic: str
    usage: str
    redefines: str
    occurs: int
    section: str
    fd_name: str
    path: str
    line: int
    from_copybook: bool
    children: list[_DataItem] = field(default_factory=list)
    root_record: str = ""


@dataclass
class _MeasuredItem:
    item: _DataItem
    offset: int
    element_bytes: int
    total_bytes: int
    children: list[_MeasuredItem] = field(default_factory=list)


@dataclass
class _DataParseState:
    source_path: str
    from_copybook: bool
    in_data: bool
    section: str
    fd_name: str
    in_exec: bool = False
    pending_line: int = 0
    pending_level: int = 0
    pending_name: str = ""
    pending_parts: list[str] = field(default_factory=list)
    items: list[_DataItem] = field(default_factory=list)
    copies_used: set[str] = field(default_factory=set)


def _mask_strings(text: str) -> str:
    return _STR_RE.sub(lambda m: " " * len(m.group(0)), text)


def _strip_period(text: str) -> str:
    masked = _mask_strings(text)
    m = _PERIOD_END_RE.search(masked)
    return text[: m.start()] if m else text


def _parse_clauses(raw: str) -> tuple[str, str, str, int]:
    cleaned = _strip_period(raw)
    masked = _mask_strings(cleaned)
    m_pic = _PIC_CLAUSE_RE.search(masked)
    pic = m_pic.group(1).rstrip(".,;").upper() if m_pic else ""
    m_usage = _USAGE_INLINE_RE.search(masked)
    usage = m_usage.group(1).upper() if m_usage else ""
    m_redef = _REDEFINES_RE.search(masked)
    redefines = m_redef.group(1).upper() if m_redef else ""
    m_occ = _OCCURS_INLINE_RE.search(masked)
    occurs = int(m_occ.group(2) or m_occ.group(1)) if m_occ else 1
    return pic, usage, redefines, max(1, occurs)


def _flush_data_item(state: _DataParseState) -> None:
    if not state.pending_level:
        return
    lvl = state.pending_level
    name = state.pending_name or "FILLER"
    line = state.pending_line
    raw = " ".join(state.pending_parts)
    state.pending_level = 0
    state.pending_name = ""
    state.pending_line = 0
    state.pending_parts = []
    if lvl in (66, 88):
        return
    pic, usage, redefines, occurs = _parse_clauses(raw)
    state.items.append(
        _DataItem(
            level=lvl,
            name=name,
            pic=pic,
            usage=usage,
            redefines=redefines,
            occurs=occurs,
            section=state.section,
            fd_name=state.fd_name if state.section == "FILE" else "",
            path=state.source_path,
            line=line,
            from_copybook=state.from_copybook,
        )
    )


def _apply_copy_replacing(lines: list[str], copy_stmt: str) -> list[str]:
    if "REPLACING" not in copy_stmt.upper():
        return lines
    idx = copy_stmt.upper().find("REPLACING")
    tail = copy_stmt[idx + len("REPLACING") :]
    pairs = [
        (m.group(1) or m.group(3), m.group(2) if m.group(1) else m.group(4))
        for m in _COPY_REPLACING_RE.finditer(tail)
    ]
    if not pairs:
        return lines
    out: list[str] = []
    for ln in lines:
        updated = ln
        for old, new in pairs:
            if old:
                updated = updated.replace(old, new)
        out.append(updated)
    return out


def _expand_copy_member(
    member: str,
    copy_stmt: str,
    state: _DataParseState,
    copybook_lines: dict[str, tuple[str, list[str]]],
    visited: set[str],
    depth: int,
) -> None:
    member_up = member.upper()
    state.copies_used.add(member_up)
    if depth >= _MAX_COPY_DEPTH or member_up in visited:
        return
    resolved = copybook_lines.get(member_up)
    if resolved is None:
        return
    cpy_path, cpy_raw_lines = resolved
    cpy_lines = _apply_copy_replacing(cpy_raw_lines, copy_stmt)
    sub_items, sub_copies = _parse_flat_data_items(
        cpy_lines,
        cpy_path,
        copybook_lines,
        default_section=state.section,
        default_fd=state.fd_name,
        assume_data=True,
        from_copybook=True,
        visited=visited | {member_up},
        depth=depth + 1,
    )
    state.items.extend(sub_items)
    state.copies_used.update(sub_copies)


def _handle_data_line(
    code: str,
    lineno: int,
    state: _DataParseState,
    copybook_lines: dict[str, tuple[str, list[str]]],
    visited: set[str],
    depth: int,
) -> None:
    masked = _mask_strings(code)
    if state.in_exec or _EXEC_START_RE.search(masked):
        _flush_data_item(state)
        m_inc = _SQL_INCLUDE_RE.search(code)
        if m_inc:
            _expand_copy_member(
                m_inc.group(1), code, state, copybook_lines, visited, depth
            )
        state.in_exec = not bool(_END_EXEC_RE.search(masked))
        return

    m_copy = _COPY_RE.search(code)
    if m_copy and "COPY" in masked.upper():
        _flush_data_item(state)
        _expand_copy_member(
            m_copy.group(1), code, state, copybook_lines, visited, depth
        )
        return

    m_fd = _FD_RE.match(code)
    if m_fd:
        _flush_data_item(state)
        state.fd_name = m_fd.group(2).upper()
        return

    _consume_item_line(code, masked, lineno, state)


def _consume_item_line(
    code: str, masked: str, lineno: int, state: _DataParseState
) -> None:
    m_item = _ITEM_RE.match(code)
    if m_item:
        _flush_data_item(state)
        raw_name = (m_item.group(2) or "").upper()
        rest = m_item.group(3) or ""
        if raw_name in _ITEM_CLAUSE_KWS:
            rest = f"{m_item.group(2)} {rest}"
            raw_name = "FILLER"
        state.pending_line = lineno
        state.pending_level = int(m_item.group(1))
        state.pending_name = raw_name or "FILLER"
        state.pending_parts = [rest]
        if _PERIOD_END_RE.search(_mask_strings(rest)):
            _flush_data_item(state)
        return
    if state.pending_level:
        state.pending_parts.append(code)
        if _PERIOD_END_RE.search(masked):
            _flush_data_item(state)


def _parse_flat_data_items(
    lines: list[str],
    source_path: str,
    copybook_lines: dict[str, tuple[str, list[str]]],
    *,
    default_section: str = "",
    default_fd: str = "",
    assume_data: bool | None = None,
    from_copybook: bool = False,
    visited: set[str] | None = None,
    depth: int = 0,
) -> tuple[list[_DataItem], set[str]]:
    code_rows = fp_source.cobol_code_lines(lines)
    if assume_data is None:
        has_div = any(_DIV_RE.match(code) for _, code in code_rows)
        in_data = not has_div
    else:
        in_data = assume_data
    state = _DataParseState(
        source_path=source_path,
        from_copybook=from_copybook,
        in_data=in_data,
        section=default_section,
        fd_name=default_fd,
    )
    vis = visited or set()
    for lineno, code in code_rows:
        m_div = _DIV_RE.match(code)
        if m_div:
            _flush_data_item(state)
            div = m_div.group(1).upper()
            if div == "PROCEDURE":
                break
            state.in_data = div == "DATA"
            state.section = ""
            state.fd_name = ""
            continue
        if not state.in_data:
            continue
        m_sec = _SEC_RE.match(code)
        if m_sec:
            _flush_data_item(state)
            state.section = m_sec.group(1).upper()
            state.fd_name = ""
            continue
        _handle_data_line(code, lineno, state, copybook_lines, vis, depth)
    _flush_data_item(state)
    return state.items, state.copies_used


def _build_item_trees(
    items: list[_DataItem], fallback_root_name: str
) -> list[_DataItem]:
    """Assemble flat COBOL items into ``01``/``77`` record trees."""
    roots: list[_DataItem] = []
    stack: list[_DataItem] = []
    for item in items:
        if item.level in (1, 77):
            stack.clear()
            item.root_record = item.name
            roots.append(item)
            if item.level == 1:
                stack.append(item)
            continue
        while stack and stack[-1].level >= item.level:
            stack.pop()
        if not stack:
            synthetic = _DataItem(
                level=1,
                name=fallback_root_name,
                pic="",
                usage="",
                redefines="",
                occurs=1,
                section=item.section,
                fd_name=item.fd_name,
                path=item.path,
                line=item.line,
                from_copybook=item.from_copybook,
                root_record=fallback_root_name,
            )
            roots.append(synthetic)
            stack.append(synthetic)
        item.root_record = stack[0].name
        stack[-1].children.append(item)
        if not item.pic:
            stack.append(item)
    return roots


def _measure_node(
    item: _DataItem,
    abs_offset: int,
    *,
    override_ids: set[int],
    override_pic: dict[str, Any] | None,
) -> _MeasuredItem:
    """Recursively measure byte offsets and sizes for *item* and its children."""
    if not item.children:
        if id(item) in override_ids and override_pic is not None:
            elem = int(override_pic["elementBytes"])
            occ = (
                int(override_pic["occurs"])
                if int(override_pic["occurs"]) > 1
                else item.occurs
            )
        else:
            info = parse_pic_size(item.pic, item.usage)
            elem = int(info["elementBytes"])
            occ = item.occurs
        return _MeasuredItem(
            item=item,
            offset=abs_offset,
            element_bytes=elem,
            total_bytes=elem * occ,
        )

    rel_cursor = 0
    max_end = 0
    spans: dict[str, tuple[int, int]] = {}
    measured_children: list[_MeasuredItem] = []
    for child in item.children:
        if child.redefines and child.redefines in spans:
            child_rel = spans[child.redefines][0]
        else:
            child_rel = rel_cursor
        measured_child = _measure_node(
            child,
            abs_offset + child_rel,
            override_ids=override_ids,
            override_pic=override_pic,
        )
        measured_children.append(measured_child)
        end = child_rel + measured_child.total_bytes
        if not child.redefines:
            rel_cursor = end
        max_end = max(max_end, end)
        if child.name != "FILLER":
            spans[child.name] = (child_rel, measured_child.total_bytes)

    return _MeasuredItem(
        item=item,
        offset=abs_offset,
        element_bytes=max_end,
        total_bytes=max_end * item.occurs,
        children=measured_children,
    )


def _flatten_measured(root: _MeasuredItem) -> dict[int, _MeasuredItem]:
    out: dict[int, _MeasuredItem] = {}
    stack = [root]
    while stack:
        node = stack.pop()
        out[id(node.item)] = node
        stack.extend(reversed(node.children))
    return out


def _collect_redefines_risks(
    old_parent: _MeasuredItem,
    new_parent: _MeasuredItem,
    record_name: str,
    seen: set[tuple[str, str, str]],
    out: list[dict[str, Any]],
) -> None:
    old_by_name = {
        c.item.name: c for c in old_parent.children if c.item.name != "FILLER"
    }
    new_by_name = {
        c.item.name: c for c in new_parent.children if c.item.name != "FILLER"
    }
    for old_c, new_c in zip(old_parent.children, new_parent.children, strict=True):
        redef = old_c.item.redefines
        if redef and redef in new_by_name and redef in old_by_name:
            old_tgt = old_by_name[redef]
            new_tgt = new_by_name[redef]
            changed = (
                old_c.total_bytes != new_c.total_bytes
                or old_tgt.total_bytes != new_tgt.total_bytes
            )
            if changed and new_c.total_bytes != new_tgt.total_bytes:
                key = (old_c.item.path, old_c.item.name, redef)
                if key not in seen:
                    seen.add(key)
                    overflow = new_c.total_bytes > new_tgt.total_bytes
                    out.append(
                        {
                            "kind": "redefines_collision",
                            "severity": "high" if overflow else "medium",
                            "path": old_c.item.path,
                            "line": old_c.item.line,
                            "record": record_name,
                            "redefiningField": old_c.item.name,
                            "targetField": redef,
                            "redefiningBytes": new_c.total_bytes,
                            "targetBytes": new_tgt.total_bytes,
                            "oldRedefiningBytes": old_c.total_bytes,
                            "oldTargetBytes": old_tgt.total_bytes,
                            "message": (
                                f"{old_c.item.name} ({new_c.total_bytes}B) REDEFINES "
                                f"{redef} ({new_tgt.total_bytes}B): "
                                + (
                                    "redefining item exceeds target width"
                                    if overflow
                                    else "redefining overlay no longer matches target width"
                                )
                            ),
                        }
                    )
        _collect_redefines_risks(old_c, new_c, record_name, seen, out)


def _find_matching_items(
    root: _DataItem, target_field: str, copybook_filter: set[str] | None
) -> list[_DataItem]:
    matched: list[_DataItem] = []
    stack = [root]
    while stack:
        item = stack.pop()
        if item.name == target_field:
            if copybook_filter is None or item.path in copybook_filter:
                matched.append(item)
        stack.extend(reversed(item.children))
    return matched


def _collect_offset_shifts(
    old_map: dict[int, _MeasuredItem],
    new_map: dict[int, _MeasuredItem],
    record_name: str,
    seen: set[tuple[str, str, str, int]],
    out: list[dict[str, Any]],
) -> None:
    for item_id, old_m in old_map.items():
        new_m = new_map[item_id]
        delta_off = new_m.offset - old_m.offset
        if delta_off == 0 or old_m.item.level == 1:
            continue
        key = (old_m.item.path, record_name, old_m.item.name, old_m.item.line)
        if key in seen:
            continue
        seen.add(key)
        out.append(
            {
                "field": old_m.item.name,
                "record": record_name,
                "path": old_m.item.path,
                "line": old_m.item.line,
                "level": f"{old_m.item.level:02d}",
                "oldOffset": old_m.offset,
                "newOffset": new_m.offset,
                "deltaBytes": delta_off,
                "bytes": new_m.total_bytes,
            }
        )


# ---------------------------------------------------------------------------
# 3. Workspace Discovery & Safe File Loading
# ---------------------------------------------------------------------------


@dataclass
class _WorkspaceFiles:
    programs: list[str]
    copybooks: list[str]
    jcl: list[str]
    ddl: list[str]
    bms: list[str]
    graph: dict[str, Any]


def _discover_workspace_files(repo: Path) -> _WorkspaceFiles:
    programs: list[str] = []
    copybooks: list[str] = []
    jcl: list[str] = []
    ddl: list[str] = []
    bms: list[str] = []
    graph_files: list[dict[str, Any]] = []

    for candidate in iter_sources([repo], suffixes=_ALL_WORKSPACE_EXTS):
        try:
            rel_raw = candidate.relative_to(repo).as_posix()
            rel_posix, _resolved = fp_source.resolve_safe_path(repo, rel_raw)
        except (ValueError, fp_source.SourceError):
            logger.debug("skipping unsafe workspace path %s", candidate, exc_info=True)
            continue
        suffix = PurePosixPath(rel_posix).suffix.lower()
        stem = PurePosixPath(rel_posix).stem.upper()
        if suffix in _COBOL_PROG_EXTS:
            programs.append(rel_posix)
            graph_files.append(
                {"p": rel_posix, "name": stem, "l": "COBOL", "kind": "program"}
            )
        elif suffix in _COBOL_COPY_EXTS:
            copybooks.append(rel_posix)
            graph_files.append(
                {"p": rel_posix, "name": stem, "l": "COBOL", "kind": "copybook"}
            )
        elif suffix in _JCL_EXTS:
            jcl.append(rel_posix)
        elif suffix in _DDL_EXTS:
            ddl.append(rel_posix)
        elif suffix in _BMS_EXTS:
            bms.append(rel_posix)

    return _WorkspaceFiles(
        programs=programs,
        copybooks=copybooks,
        jcl=jcl,
        ddl=ddl,
        bms=bms,
        graph={"files": graph_files},
    )


def _read_lines_safe(repo: Path, rel_posix: str) -> list[str] | None:
    try:
        _rel, lines, _enc = fp_source.read_source_lines(repo, rel_posix)
        return lines
    except (fp_source.SourceError, OSError):
        logger.debug("could not read workspace file %s", rel_posix, exc_info=True)
        return None


# ---------------------------------------------------------------------------
# 4. COBOL Program Metadata, MOVE Truncation & CALL USING Propagation
# ---------------------------------------------------------------------------


@dataclass
class _ProgramRecord:
    name: str
    path: str
    lines: list[str]
    trees: list[_DataItem]
    measured_old: dict[str, tuple[_DataItem, _MeasuredItem]]
    copies_used: set[str]
    assigns: dict[str, str]
    proc_using: list[str]
    proc_stmts: list[tuple[int, str]]
    fd_records: list[tuple[str, _DataItem]]


def _extract_program_id(lines: list[str], fallback: str) -> str:
    for _lineno, code in fp_source.cobol_code_lines(lines):
        m = _PROG_ID_RE.search(code)
        if m:
            return m.group(1).upper()
        if _DIV_RE.match(code) and "PROCEDURE" in code.upper():
            break
    return fallback.upper()


def _extract_proc_using(lines: list[str]) -> list[str]:
    collecting = False
    chunks: list[str] = []
    for _lineno, code in fp_source.cobol_code_lines(lines):
        if not collecting:
            m = _DIV_RE.match(code)
            if m and m.group(1).upper() == "PROCEDURE":
                rest = m.group(2)
                if "USING" not in rest.upper():
                    if _PERIOD_END_RE.search(rest):
                        return []
                collecting = True
                chunks.append(rest)
                if _PERIOD_END_RE.search(rest):
                    break
        else:
            chunks.append(code)
            if _PERIOD_END_RE.search(code):
                break
    joined = " ".join(chunks)
    m_using = re.search(r"(?<![A-Z0-9-])USING(?![A-Z0-9-])\s+(.+)$", joined, re.I)
    if not m_using:
        return []
    tail = _PROC_USING_STOP_RE.split(m_using.group(1), maxsplit=1)[0]
    params: list[str] = []
    for tok in _IDENT_TOKEN_RE.findall(tail):
        up = tok.upper()
        if up not in _CALL_MODIFIERS:
            params.append(up)
    return params


def _collect_proc_statements(lines: list[str]) -> list[tuple[int, str]]:
    """Collect PROCEDURE DIVISION statements as ``(start_line, joined_code)``."""
    stmts: list[tuple[int, str]] = []
    in_proc = False
    buf: list[tuple[int, str]] = []

    def _flush() -> None:
        if buf:
            stmts.append((buf[0][0], " ".join(part.strip() for _, part in buf)))
            buf.clear()

    for lineno, code in fp_source.cobol_code_lines(lines):
        if not in_proc:
            m_div = _DIV_RE.match(code)
            if m_div and m_div.group(1).upper() == "PROCEDURE":
                in_proc = True
            continue
        masked = _mask_strings(code)
        if buf and _VERB_START_RE.match(masked):
            _flush()
        buf.append((lineno, code))
        if _PERIOD_END_RE.search(masked):
            _flush()
    _flush()
    return stmts


def _index_measured_symbols(
    trees: list[_DataItem],
) -> dict[str, tuple[_DataItem, _MeasuredItem]]:
    out: dict[str, tuple[_DataItem, _MeasuredItem]] = {}
    for root in trees:
        measured = _measure_node(root, 0, override_ids=set(), override_pic=None)
        for node in _flatten_measured(measured).values():
            if node.item.name != "FILLER":
                out.setdefault(node.item.name, (node.item, node))
    return out


def _load_program(
    repo: Path,
    rel_posix: str,
    copybook_lines: dict[str, tuple[str, list[str]]],
) -> _ProgramRecord | None:
    lines = _read_lines_safe(repo, rel_posix)
    if lines is None:
        return None
    stem = PurePosixPath(rel_posix).stem.upper()
    prog_name = _extract_program_id(lines, stem)
    flat_items, copies_used = _parse_flat_data_items(
        lines, rel_posix, copybook_lines, from_copybook=False
    )
    trees = _build_item_trees(flat_items, stem)
    measured_old = _index_measured_symbols(trees)
    analysis = fp_source.extract_analysis(lines, "COBOL")
    assigns = {
        str(a.get("fileName") or "").upper(): str(a.get("dd") or "").upper()
        for a in analysis.get("assigns") or []
        if a.get("fileName") and a.get("dd")
    }
    fd_records = [(r.fd_name, r) for r in trees if r.fd_name]
    return _ProgramRecord(
        name=prog_name,
        path=rel_posix,
        lines=lines,
        trees=trees,
        measured_old=measured_old,
        copies_used=copies_used,
        assigns=assigns,
        proc_using=_extract_proc_using(lines),
        proc_stmts=_collect_proc_statements(lines),
        fd_records=fd_records,
    )


def _clean_cobol_operand(raw: str) -> str:
    cleaned = _SUBSCRIPT_RE.sub("", raw)
    cleaned = _QUAL_OF_RE.sub("", cleaned)
    cleaned = cleaned.strip(".,; \t")
    m = _IDENT_TOKEN_RE.match(cleaned)
    return m.group(0).upper() if m else ""


def _parse_move_receivers(tail: str) -> list[str]:
    stripped = _SUBSCRIPT_RE.sub("", tail)
    stripped = _QUAL_OF_RE.sub("", stripped)
    stripped = _strip_period(stripped)
    receivers: list[str] = []
    for tok in _IDENT_TOKEN_RE.findall(stripped):
        up = tok.upper()
        if up in _MOVE_STOP_TOKENS:
            break
        receivers.append(up)
    return receivers


def _receiver_truncates(
    recv_item: _DataItem,
    recv_measured: _MeasuredItem,
    req_spec: dict[str, Any],
) -> tuple[bool, int, int]:
    """Return ``(truncates, required_size, receiver_size)``."""
    req_bytes = int(req_spec["bytes"])
    req_disp = int(req_spec["displayLength"]) or req_bytes
    if recv_item.children:
        return (
            recv_measured.total_bytes < req_bytes,
            req_bytes,
            recv_measured.total_bytes,
        )

    recv_info = parse_pic_size(recv_item.pic, recv_item.usage)
    if not recv_info["valid"]:
        return False, req_bytes, recv_measured.total_bytes

    recv_bytes = int(recv_info["bytes"])
    recv_disp = int(recv_info["displayLength"]) or recv_bytes
    if req_spec["category"] == "numeric" and recv_info["category"] == "numeric":
        if int(recv_info["integerDigits"]) < int(req_spec["integerDigits"]) or int(
            recv_info["decimalDigits"]
        ) < int(req_spec["decimalDigits"]):
            return True, req_bytes, recv_bytes
        return False, req_bytes, recv_bytes
    if recv_disp < req_disp or recv_bytes < req_bytes:
        return True, req_bytes, recv_bytes
    return False, req_bytes, recv_bytes


def _check_move_truncations(
    prog: _ProgramRecord,
    tracked_fields: set[str],
    req_spec: dict[str, Any],
    modified_copybook_paths: set[str],
    seen: set[tuple[str, int, str, str]],
    out: list[dict[str, Any]],
) -> None:
    if int(req_spec["bytes"]) <= 0:
        return
    for lineno, stmt in prog.proc_stmts:
        m = _MOVE_STMT_RE.search(_mask_strings(stmt))
        if not m:
            continue
        is_corr = bool(m.group(1))
        src_name = _clean_cobol_operand(m.group(2))
        if not src_name:
            continue
        receivers = _parse_move_receivers(m.group(3))
        if is_corr:
            _check_corr_move(
                prog,
                lineno,
                src_name,
                receivers,
                tracked_fields,
                req_spec,
                modified_copybook_paths,
                seen,
                out,
            )
            continue
        if src_name not in tracked_fields:
            continue
        for recv_name in receivers:
            _evaluate_move_receiver(
                prog,
                lineno,
                src_name,
                recv_name,
                req_spec,
                modified_copybook_paths,
                seen,
                out,
            )


def _check_corr_move(
    prog: _ProgramRecord,
    lineno: int,
    src_group: str,
    receivers: list[str],
    tracked_fields: set[str],
    req_spec: dict[str, Any],
    modified_copybook_paths: set[str],
    seen: set[tuple[str, int, str, str]],
    out: list[dict[str, Any]],
) -> None:
    src_entry = prog.measured_old.get(src_group)
    if src_entry is None:
        return
    matching_src = [c for c in src_entry[0].children if c.name in tracked_fields]
    if not matching_src:
        return
    for recv_group in receivers:
        recv_entry = prog.measured_old.get(recv_group)
        if recv_entry is None:
            continue
        recv_children = {c.item.name: c for c in recv_entry[1].children}
        for child in matching_src:
            recv_measured = recv_children.get(child.name)
            if recv_measured is not None:
                _record_move_truncation(
                    prog,
                    lineno,
                    child.name,
                    recv_measured.item,
                    recv_measured,
                    req_spec,
                    modified_copybook_paths,
                    seen,
                    out,
                )


def _evaluate_move_receiver(
    prog: _ProgramRecord,
    lineno: int,
    src_name: str,
    recv_name: str,
    req_spec: dict[str, Any],
    modified_copybook_paths: set[str],
    seen: set[tuple[str, int, str, str]],
    out: list[dict[str, Any]],
) -> None:
    entry = prog.measured_old.get(recv_name)
    if entry is None:
        return
    _record_move_truncation(
        prog,
        lineno,
        src_name,
        entry[0],
        entry[1],
        req_spec,
        modified_copybook_paths,
        seen,
        out,
    )


def _record_move_truncation(
    prog: _ProgramRecord,
    lineno: int,
    src_name: str,
    recv_item: _DataItem,
    recv_measured: _MeasuredItem,
    req_spec: dict[str, Any],
    modified_copybook_paths: set[str],
    seen: set[tuple[str, int, str, str]],
    out: list[dict[str, Any]],
) -> None:
    if recv_item.name == src_name and recv_item.path in modified_copybook_paths:
        return
    truncates, req_bytes, recv_bytes = _receiver_truncates(
        recv_item, recv_measured, req_spec
    )
    if not truncates:
        return
    key = (prog.path, lineno, src_name, recv_item.name)
    if key in seen:
        return
    seen.add(key)
    recv_pic = recv_item.pic or f"GROUP({recv_bytes}B)"
    out.append(
        {
            "kind": "move_truncation",
            "severity": "high",
            "program": prog.name,
            "path": prog.path,
            "line": lineno,
            "sourceField": src_name,
            "targetField": recv_item.name,
            "requiredBytes": req_bytes,
            "targetBytes": recv_bytes,
            "targetPic": recv_pic,
            "message": (
                f"MOVE {src_name} ({req_bytes}B) to {recv_item.name} "
                f"({recv_pic}, {recv_bytes}B) will truncate"
            ),
        }
    )


def _extract_call_using_args(stmt: str) -> tuple[str, list[str]] | None:
    m = _CALL_USING_RE.search(stmt)
    if not m:
        return None
    callee = m.group(1).upper()
    tail = _CALL_STOP_RE.split(m.group(2), maxsplit=1)[0]
    tail = _SUBSCRIPT_RE.sub("", tail)
    tail = _QUAL_OF_RE.sub("", tail)
    tail = _strip_period(tail)
    args = [
        tok.upper()
        for tok in _IDENT_TOKEN_RE.findall(tail)
        if tok.upper() not in _CALL_MODIFIERS
    ]
    return callee, args


def _propagate_call_using(
    programs_by_name: dict[str, _ProgramRecord],
    affected_tracked: dict[str, set[str]],
    affected_reasons: dict[str, set[str]],
    target_field: str,
    req_field_bytes: int,
    new_record_bytes_by_key: dict[tuple[str, str], int],
    modified_copybook_paths: set[str],
    truncation_risks: list[dict[str, Any]],
) -> None:
    queue = list(affected_tracked.keys())
    visited_edges: set[tuple[str, str, int, str]] = set()
    seen_risks: set[tuple[str, str, int, str]] = set()

    while queue:
        caller_path = queue.pop(0)
        caller = next(
            (p for p in programs_by_name.values() if p.path == caller_path), None
        )
        if caller is None:
            continue
        tracked = set(affected_tracked.get(caller_path, set()))
        containing_records = {
            r.name: new_record_bytes_by_key[(caller_path, r.name)]
            for r in caller.trees
            if (caller_path, r.name) in new_record_bytes_by_key
        }
        for lineno, stmt in caller.proc_stmts:
            parsed = _extract_call_using_args(stmt)
            if parsed is None:
                continue
            callee_name, args = parsed
            callee = programs_by_name.get(callee_name)
            if callee is None:
                continue
            _match_call_arguments(
                caller,
                callee,
                lineno,
                args,
                tracked,
                containing_records,
                target_field,
                req_field_bytes,
                modified_copybook_paths,
                affected_tracked,
                affected_reasons,
                visited_edges,
                seen_risks,
                truncation_risks,
                queue,
            )


def _match_call_arguments(
    caller: _ProgramRecord,
    callee: _ProgramRecord,
    lineno: int,
    args: list[str],
    tracked: set[str],
    containing_records: dict[str, int],
    target_field: str,
    req_field_bytes: int,
    modified_copybook_paths: set[str],
    affected_tracked: dict[str, set[str]],
    affected_reasons: dict[str, set[str]],
    visited_edges: set[tuple[str, str, int, str]],
    seen_risks: set[tuple[str, str, int, str]],
    truncation_risks: list[dict[str, Any]],
    queue: list[str],
) -> None:
    for idx, arg in enumerate(args):
        is_direct = arg in tracked
        is_record = arg in containing_records
        if not is_direct and not is_record:
            continue
        if idx >= len(callee.proc_using):
            continue
        callee_param = callee.proc_using[idx]
        edge = (caller.path, callee.path, idx, callee_param)
        if edge in visited_edges:
            continue
        visited_edges.add(edge)

        req_bytes = (
            containing_records[arg] if is_record and not is_direct else req_field_bytes
        )
        _check_callee_linkage_param(
            caller,
            callee,
            lineno,
            idx,
            arg,
            callee_param,
            req_bytes,
            modified_copybook_paths,
            seen_risks,
            truncation_risks,
        )
        callee_fields = affected_tracked.setdefault(callee.path, set())
        before_len = len(callee_fields)
        callee_fields.add(callee_param)
        if target_field in callee.measured_old:
            callee_fields.add(target_field)
        affected_reasons.setdefault(callee.path, set()).add("call_using")
        if len(callee_fields) > before_len:
            queue.append(callee.path)


def _check_callee_linkage_param(
    caller: _ProgramRecord,
    callee: _ProgramRecord,
    call_line: int,
    param_idx: int,
    arg_name: str,
    callee_param: str,
    req_bytes: int,
    modified_copybook_paths: set[str],
    seen_risks: set[tuple[str, str, int, str]],
    truncation_risks: list[dict[str, Any]],
) -> None:
    entry = callee.measured_old.get(callee_param)
    if entry is None or req_bytes <= 0:
        return
    lk_item, lk_measured = entry
    if lk_item.path in modified_copybook_paths:
        return
    if lk_measured.total_bytes >= req_bytes:
        return
    key = (caller.name, callee.name, param_idx, callee_param)
    if key in seen_risks:
        return
    seen_risks.add(key)
    lk_pic = lk_item.pic or f"GROUP({lk_measured.total_bytes}B)"
    truncation_risks.append(
        {
            "kind": "linkage_mismatch",
            "severity": "high",
            "caller": caller.name,
            "callee": callee.name,
            "program": callee.name,
            "path": callee.path,
            "line": lk_item.line,
            "callLine": call_line,
            "parameterIndex": param_idx,
            "sourceField": arg_name,
            "targetField": callee_param,
            "requiredBytes": req_bytes,
            "targetBytes": lk_measured.total_bytes,
            "targetPic": lk_pic,
            "message": (
                f"CALL '{callee.name}' USING {arg_name} ({req_bytes}B) at param "
                f"#{param_idx + 1} mismatches LINKAGE {callee_param} "
                f"({lk_pic}, {lk_measured.total_bytes}B)"
            ),
        }
    )


# ---------------------------------------------------------------------------
# 5. JCL LRECL, DB2 DDL Column Width & BMS Screen Field Risks
# ---------------------------------------------------------------------------


@dataclass
class _JclDdInfo:
    path: str
    line: int
    job: str
    step: str
    pgm: str
    dd_name: str
    dsn: str
    lrecl: int | None
    recfm: str


def _update_jcl_dd_attrs(text: str, dd: _JclDdInfo) -> None:
    if not dd.dsn:
        m_dsn = _JCL_DSN_RE.search(text)
        if m_dsn:
            dd.dsn = m_dsn.group(1).upper()
    if dd.lrecl is None:
        m_lrecl = _JCL_LRECL_RE.search(text)
        if m_lrecl:
            dd.lrecl = int(m_lrecl.group(1))
    if not dd.recfm:
        m_recfm = _JCL_RECFM_RE.search(text)
        if m_recfm:
            dd.recfm = m_recfm.group(1).upper()


def _parse_jcl_dds(lines: list[str], rel_posix: str) -> list[_JclDdInfo]:
    dds: list[_JclDdInfo] = []
    job = PurePosixPath(rel_posix).stem.upper()
    step = ""
    pgm = ""
    pending: _JclDdInfo | None = None

    for lineno, line in enumerate(lines, 1):
        if line.startswith("//*") or not line.startswith("//"):
            pending = None
            continue
        m_job = _JCL_JOB_RE.match(line)
        if m_job:
            job = (m_job.group(1) or job).upper()
            pending = None
            continue
        m_exec = _JCL_EXEC_RE.match(line)
        if m_exec:
            step = (m_exec.group(1) or "").upper()
            m_pgm = _JCL_PGM_RE.search(m_exec.group(2))
            pgm = m_pgm.group(1).upper() if m_pgm else ""
            pending = None
            continue
        m_dd = _JCL_DD_RE.match(line)
        if m_dd:
            pending = _JclDdInfo(
                path=rel_posix,
                line=lineno,
                job=job,
                step=step,
                pgm=pgm,
                dd_name=m_dd.group(1).upper(),
                dsn="",
                lrecl=None,
                recfm="",
            )
            _update_jcl_dd_attrs(m_dd.group(2), pending)
            dds.append(pending)
            continue
        if pending is not None and line.startswith("// "):
            _update_jcl_dd_attrs(line, pending)
        else:
            pending = None
    return dds


def _check_jcl_lrecl_risks(
    repo: Path,
    jcl_paths: list[str],
    affected_fds: list[dict[str, Any]],
    all_program_names: set[str],
) -> list[dict[str, Any]]:
    if not affected_fds or not jcl_paths:
        return []
    all_dds: list[_JclDdInfo] = []
    for rel_posix in jcl_paths:
        lines = _read_lines_safe(repo, rel_posix)
        if lines is not None:
            all_dds.extend(_parse_jcl_dds(lines, rel_posix))

    risks: list[dict[str, Any]] = []
    seen: set[tuple[str, int, str, str]] = set()
    for fd in affected_fds:
        dd_target = str(fd["ddName"])
        prog_name = str(fd["program"])
        old_rec = int(fd["oldRecordBytes"])
        new_rec = int(fd["newRecordBytes"])
        rec_name = str(fd["record"])
        for dd in all_dds:
            if dd.dd_name != dd_target or dd.lrecl is None:
                continue
            if dd.pgm and dd.pgm != prog_name and dd.pgm in all_program_names:
                continue
            is_var = dd.recfm.startswith("V")
            required_lrecl = new_rec + 4 if is_var else new_rec
            if required_lrecl <= dd.lrecl:
                continue
            key = (dd.path, dd.line, dd.dd_name, rec_name)
            if key in seen:
                continue
            seen.add(key)
            rdw_note = " (includes 4B RDW for RECFM=V/VB)" if is_var else ""
            risks.append(
                {
                    "kind": "jcl_lrecl_mismatch",
                    "severity": "high",
                    "path": dd.path,
                    "line": dd.line,
                    "job": dd.job,
                    "step": dd.step,
                    "program": prog_name,
                    "ddName": dd.dd_name,
                    "dsn": dd.dsn,
                    "lrecl": dd.lrecl,
                    "recfm": dd.recfm,
                    "oldRecordBytes": old_rec,
                    "newRecordBytes": new_rec,
                    "record": rec_name,
                    "message": (
                        f"JCL DD {dd.dd_name} has LRECL={dd.lrecl}, smaller than "
                        f"new record size {required_lrecl}B ({rec_name}){rdw_note}"
                    ),
                }
            )
    return risks


def _candidate_column_names(field_name: str) -> set[str]:
    norm = field_name.upper().replace("-", "_")
    names = {norm}
    for prefix in _COMMON_FIELD_PREFIXES:
        p_norm = prefix.replace("-", "_")
        if norm.startswith(p_norm) and len(norm) > len(p_norm):
            names.add(norm[len(p_norm) :])
    return names


def _ddl_column_exceeded(
    data_type: str, req_spec: dict[str, Any]
) -> tuple[bool, int, int]:
    """Return ``(mismatch, column_capacity, required_capacity)``."""
    req_bytes = int(req_spec["bytes"])
    req_disp = int(req_spec["displayLength"]) or req_bytes
    m_char = _DDL_CHAR_RE.match(data_type)
    if m_char:
        col_len = int(m_char.group(1))
        return col_len < req_disp, col_len, req_disp

    m_dec = _DDL_DEC_RE.match(data_type)
    if m_dec:
        prec = int(m_dec.group(1))
        scale = int(m_dec.group(2)) if m_dec.group(2) else 0
        if int(req_spec["digits"]) > 0:
            mismatch = (
                int(req_spec["digits"]) > prec
                or int(req_spec["integerDigits"]) > (prec - scale)
                or int(req_spec["decimalDigits"]) > scale
            )
            return mismatch, prec, int(req_spec["digits"])
        return prec < req_disp, prec, req_disp

    m_int = _DDL_INT_RE.match(data_type)
    if m_int:
        kind = m_int.group(1).upper()
        max_digits = (
            4 if kind == "SMALLINT" else (9 if kind in ("INT", "INTEGER") else 18)
        )
        req_digits = int(req_spec["digits"]) or req_disp
        return max_digits < req_digits, max_digits, req_digits

    return False, 0, req_disp


def _check_ddl_width_risks(
    repo: Path,
    ddl_paths: list[str],
    field_name: str,
    req_spec: dict[str, Any],
) -> list[dict[str, Any]]:
    if not ddl_paths or int(req_spec["bytes"]) <= 0:
        return []
    candidates = _candidate_column_names(field_name)
    risks: list[dict[str, Any]] = []
    for rel_posix in ddl_paths:
        lines = _read_lines_safe(repo, rel_posix)
        if lines is None:
            continue
        ddl_defs = parse_ddl("\n".join(lines))
        for table in ddl_defs.tables:
            for col in table.columns:
                col_norm = col.name.upper().replace("-", "_")
                if col_norm not in candidates:
                    continue
                mismatch, col_cap, req_cap = _ddl_column_exceeded(
                    col.data_type, req_spec
                )
                if not mismatch:
                    continue
                risks.append(
                    {
                        "kind": "ddl_width_mismatch",
                        "severity": "high",
                        "path": rel_posix,
                        "line": table.line,
                        "table": table.name,
                        "column": col.name,
                        "columnType": col.data_type,
                        "columnWidth": col_cap,
                        "requiredWidth": req_cap,
                        "message": (
                            f"DB2 column {table.name}.{col.name} ({col.data_type}) "
                            f"is narrower than {field_name} (needs {req_cap})"
                        ),
                    }
                )
    return risks


def _bms_name_matches(bms_name: str, field_name: str) -> bool:
    bms_up = bms_name.upper()
    bms_compact = bms_up.replace("-", "").replace("_", "")
    for cand in _candidate_column_names(field_name):
        cand_compact = cand.replace("_", "")
        if bms_compact == cand_compact:
            return True
    return False


def _check_bms_truncation_risks(
    repo: Path,
    bms_paths: list[str],
    field_name: str,
    req_spec: dict[str, Any],
) -> list[dict[str, Any]]:
    if not bms_paths or int(req_spec["bytes"]) <= 0:
        return []
    req_width = int(req_spec["displayLength"]) or int(req_spec["bytes"])
    risks: list[dict[str, Any]] = []
    for rel_posix in bms_paths:
        lines = _read_lines_safe(repo, rel_posix)
        if lines is None:
            continue
        bms_defs = parse_bms("\n".join(lines))
        for mapset in bms_defs.mapsets:
            for bms_map in mapset.maps:
                for bms_field in bms_map.fields:
                    if not bms_field.name or bms_field.length is None:
                        continue
                    if not _bms_name_matches(bms_field.name, field_name):
                        continue
                    if bms_field.length >= req_width:
                        continue
                    risks.append(
                        {
                            "kind": "bms_truncation",
                            "severity": "high",
                            "path": rel_posix,
                            "line": bms_field.line,
                            "mapset": mapset.name,
                            "map": bms_map.name,
                            "bmsField": bms_field.name,
                            "bmsLength": bms_field.length,
                            "requiredLength": req_width,
                            "message": (
                                f"BMS field {bms_map.name}.{bms_field.name} "
                                f"(LENGTH={bms_field.length}) truncates {field_name} "
                                f"(needs {req_width})"
                            ),
                        }
                    )
    return risks


# ---------------------------------------------------------------------------
# 6. Top-Level Workspace Orchestration
# ---------------------------------------------------------------------------


def _match_copybook_filter(
    copybooks: list[str], copybook: str | None
) -> set[str] | None:
    if not copybook:
        return None
    cleaned = copybook.strip().replace("\\", "/")
    target_up = cleaned.upper()
    target_stem = PurePosixPath(cleaned).stem.upper()
    matched: set[str] = set()
    for rel in copybooks:
        pure = PurePosixPath(rel)
        if (
            rel.upper() == target_up
            or pure.name.upper() == target_up
            or pure.stem.upper() == target_stem
        ):
            matched.add(rel)
    return matched


def _load_copybooks(
    repo: Path, copybook_paths: list[str]
) -> dict[str, tuple[str, list[str]]]:
    loaded: dict[str, tuple[str, list[str]]] = {}
    for rel_posix in copybook_paths:
        lines = _read_lines_safe(repo, rel_posix)
        if lines is None:
            continue
        pure = PurePosixPath(rel_posix)
        loaded.setdefault(pure.stem.upper(), (rel_posix, lines))
        loaded.setdefault(pure.name.upper(), (rel_posix, lines))
    return loaded


def _analyze_tree_for_field(
    root: _DataItem,
    target_field: str,
    copybook_filter: set[str] | None,
    new_pic_info: dict[str, Any] | None,
    seen_defs: set[tuple[str, int, str]],
    seen_shifts: set[tuple[str, str, str, int]],
    seen_redefs: set[tuple[str, str, str]],
    definitions: list[dict[str, Any]],
    offset_shifts: list[dict[str, Any]],
    redefines_risks: list[dict[str, Any]],
) -> tuple[bool, int, int]:
    matches = _find_matching_items(root, target_field, copybook_filter)
    if not matches:
        return False, 0, 0
    override_ids = {id(m) for m in matches}
    old_tree = _measure_node(root, 0, override_ids=set(), override_pic=None)
    new_tree = _measure_node(
        root, 0, override_ids=override_ids, override_pic=new_pic_info
    )
    old_map = _flatten_measured(old_tree)
    new_map = _flatten_measured(new_tree)

    for item in matches:
        old_m = old_map[id(item)]
        new_m = new_map[id(item)]
        key = (item.path, item.line, item.name)
        if key not in seen_defs:
            seen_defs.add(key)
            definitions.append(
                {
                    "field": item.name,
                    "path": item.path,
                    "line": item.line,
                    "level": f"{item.level:02d}",
                    "pic": item.pic,
                    "usage": item.usage or "DISPLAY",
                    "bytes": old_m.total_bytes,
                    "newBytes": new_m.total_bytes,
                    "deltaBytes": new_m.total_bytes - old_m.total_bytes,
                    "offset": old_m.offset,
                    "record": root.name,
                    "recordBytes": old_tree.total_bytes,
                    "newRecordBytes": new_tree.total_bytes,
                    "section": item.section,
                    "fromCopybook": item.from_copybook,
                    "occurs": item.occurs,
                }
            )

    if new_pic_info is not None:
        _collect_offset_shifts(old_map, new_map, root.name, seen_shifts, offset_shifts)
        _collect_redefines_risks(
            old_tree, new_tree, root.name, seen_redefs, redefines_risks
        )

    return True, old_tree.total_bytes, new_tree.total_bytes


def _trace_program_entry(
    repo: Path,
    graph: dict[str, Any],
    prog: _ProgramRecord,
    tracked_fields: set[str],
    reasons: set[str],
    affected_copybook_stems: set[str],
) -> dict[str, Any]:
    events: list[dict[str, Any]] = []
    counts = {"writes": 0, "reads": 0, "conds": 0, "passes": 0}
    seen_ev: set[tuple[int, str, str]] = set()
    for fld in sorted(tracked_fields):
        if not COBOL_FIELD_RE.match(fld):
            continue
        try:
            flow = fp_extra.trace_cobol_field_flow(repo, graph, prog.path, fld)
        except (fp_source.SourceError, OSError):
            logger.debug(
                "field flow trace failed for %s:%s", prog.path, fld, exc_info=True
            )
            continue
        for key in counts:
            counts[key] += int(flow["counts"].get(key, 0))
        for ev in flow.get("events") or []:
            ev_key = (int(ev["line"]), str(ev["role"]), str(ev["op"]))
            if ev_key not in seen_ev:
                seen_ev.add(ev_key)
                events.append(ev)
    events.sort(key=lambda e: int(e["line"]))
    return {
        "program": prog.name,
        "path": prog.path,
        "copybooks": sorted(prog.copies_used & affected_copybook_stems),
        "reasons": sorted(reasons),
        "trackedFields": sorted(tracked_fields),
        "counts": counts,
        "references": events[:50],
    }


def _compute_severity(
    redefines_risks: list[dict[str, Any]],
    truncation_risks: list[dict[str, Any]],
    jcl_risks: list[dict[str, Any]],
    ddl_risks: list[dict[str, Any]],
    bms_risks: list[dict[str, Any]],
    offset_shifts: list[dict[str, Any]],
    programs_affected: int,
) -> tuple[int, str]:
    buckets = [redefines_risks, truncation_risks, jcl_risks, ddl_risks, bms_risks]
    all_risks = [r for b in buckets for r in b]
    total = len(all_risks)
    high_count = sum(1 for r in all_risks if r.get("severity") == "high")
    active_categories = sum(1 for b in buckets if b)
    if high_count >= 3 or (high_count >= 1 and active_categories >= 2):
        return total, "critical"
    if high_count >= 1:
        return total, "high"
    if total > 0 or offset_shifts:
        return total, "medium"
    if programs_affected > 0:
        return total, "low"
    return 0, "none"


def _effective_req_spec(
    definitions: list[dict[str, Any]], new_pic_info: dict[str, Any] | None
) -> dict[str, Any]:
    if new_pic_info is not None:
        return new_pic_info
    if definitions:
        first = definitions[0]
        return parse_pic_size(
            str(first["pic"]), str(first["usage"]), occurs=int(first["occurs"])
        )
    return parse_pic_size("")


def _scan_standalone_copybooks(
    workspace: _WorkspaceFiles,
    copybook_lines: dict[str, tuple[str, list[str]]],
    target_field: str,
    copybook_filter: set[str] | None,
    new_pic_info: dict[str, Any] | None,
    seen_defs: set[tuple[str, int, str]],
    seen_shifts: set[tuple[str, str, str, int]],
    seen_redefs: set[tuple[str, str, str]],
    definitions: list[dict[str, Any]],
    offset_shifts: list[dict[str, Any]],
    redefines_risks: list[dict[str, Any]],
) -> tuple[set[str], set[str]]:
    affected_copy_paths: set[str] = set()
    affected_copy_stems: set[str] = set()
    for rel_posix in workspace.copybooks:
        if copybook_filter is not None and rel_posix not in copybook_filter:
            continue
        stem = PurePosixPath(rel_posix).stem.upper()
        entry = copybook_lines.get(stem)
        if entry is None:
            continue
        flat, _ = _parse_flat_data_items(
            entry[1], rel_posix, copybook_lines, assume_data=True, from_copybook=True
        )
        trees = _build_item_trees(flat, stem)
        for root in trees:
            found, _old_b, _new_b = _analyze_tree_for_field(
                root,
                target_field,
                copybook_filter,
                new_pic_info,
                seen_defs,
                seen_shifts,
                seen_redefs,
                definitions,
                offset_shifts,
                redefines_risks,
            )
            if found:
                affected_copy_paths.add(rel_posix)
                affected_copy_stems.add(stem)
    return affected_copy_paths, affected_copy_stems


def _scan_program_layouts(
    programs: list[_ProgramRecord],
    target_field: str,
    copybook_filter: set[str] | None,
    affected_copy_stems: set[str],
    new_pic_info: dict[str, Any] | None,
    seen_defs: set[tuple[str, int, str]],
    seen_shifts: set[tuple[str, str, str, int]],
    seen_redefs: set[tuple[str, str, str]],
    definitions: list[dict[str, Any]],
    offset_shifts: list[dict[str, Any]],
    redefines_risks: list[dict[str, Any]],
) -> tuple[
    dict[str, set[str]],
    dict[str, set[str]],
    dict[tuple[str, str], int],
    list[dict[str, Any]],
]:
    affected_tracked: dict[str, set[str]] = {}
    affected_reasons: dict[str, set[str]] = {}
    new_record_bytes: dict[tuple[str, str], int] = {}
    affected_fds: list[dict[str, Any]] = []
    field_word_re = re.compile(
        rf"(?<![A-Z0-9-]){re.escape(target_field)}(?![A-Z0-9-])", re.IGNORECASE
    )

    for prog in programs:
        uses_copy = bool(prog.copies_used & affected_copy_stems)
        found_in_data = False
        for root in prog.trees:
            found, old_rec_b, new_rec_b = _analyze_tree_for_field(
                root,
                target_field,
                copybook_filter,
                new_pic_info,
                seen_defs,
                seen_shifts,
                seen_redefs,
                definitions,
                offset_shifts,
                redefines_risks,
            )
            if found:
                found_in_data = True
                new_record_bytes[(prog.path, root.name)] = new_rec_b
                if root.fd_name and root.fd_name in prog.assigns:
                    affected_fds.append(
                        {
                            "program": prog.name,
                            "path": prog.path,
                            "fdName": root.fd_name,
                            "ddName": prog.assigns[root.fd_name],
                            "record": root.name,
                            "oldRecordBytes": old_rec_b,
                            "newRecordBytes": new_rec_b,
                        }
                    )
        has_proc_ref = any(field_word_re.search(stmt) for _, stmt in prog.proc_stmts)
        if uses_copy or found_in_data or (copybook_filter is None and has_proc_ref):
            affected_tracked.setdefault(prog.path, set()).add(target_field)
            reasons = affected_reasons.setdefault(prog.path, set())
            if uses_copy:
                reasons.add("copybook")
            if found_in_data and not uses_copy:
                reasons.add("definition")
            if has_proc_ref:
                reasons.add("reference")

    return affected_tracked, affected_reasons, new_record_bytes, affected_fds


def analyze_field_impact(
    repo: Path | str,
    field_name: str,
    *,
    new_pic: str | None = None,
    copybook: str | None = None,
) -> dict[str, Any]:
    """Analyze cross-program impact of inspecting or resizing *field_name* in *repo*.

    Returns a JSON-serializable ``FieldImpactReport`` dictionary containing byte
    sizing, definitions, sibling offset shifts, ``REDEFINES`` collisions,
    affected programs, ``MOVE`` / ``CALL USING`` truncation risks, JCL ``LRECL``
    mismatches, DB2 DDL column width mismatches, and BMS screen truncations.
    """
    repo_path = Path(repo).resolve()
    if not repo_path.is_dir():
        raise ValueError(f"Repository path is not a directory: {repo}")
    target_field = field_name.strip().upper()
    if not target_field or not COBOL_FIELD_RE.match(target_field):
        raise ValueError(f"Invalid COBOL field name: {field_name!r}")

    new_pic_info: dict[str, Any] | None = None
    normalized_new_pic: str | None = None
    if new_pic is not None and new_pic.strip():
        new_pic_info = parse_pic_size(new_pic)
        if not new_pic_info["valid"]:
            raise ValueError(f"Invalid COBOL PICTURE specification: {new_pic!r}")
        usage_part = (
            f" {new_pic_info['usage']}"
            if new_pic_info["usage"] and new_pic_info["usage"] != "DISPLAY"
            else ""
        )
        normalized_new_pic = f"{new_pic_info['pic']}{usage_part}".strip()

    workspace = _discover_workspace_files(repo_path)
    copybook_lines = _load_copybooks(repo_path, workspace.copybooks)
    copybook_filter = _match_copybook_filter(workspace.copybooks, copybook)

    definitions: list[dict[str, Any]] = []
    offset_shifts: list[dict[str, Any]] = []
    redefines_risks: list[dict[str, Any]] = []
    seen_defs: set[tuple[str, int, str]] = set()
    seen_shifts: set[tuple[str, str, str, int]] = set()
    seen_redefs: set[tuple[str, str, str]] = set()

    affected_copy_paths, affected_copy_stems = _scan_standalone_copybooks(
        workspace,
        copybook_lines,
        target_field,
        copybook_filter,
        new_pic_info,
        seen_defs,
        seen_shifts,
        seen_redefs,
        definitions,
        offset_shifts,
        redefines_risks,
    )

    programs = [
        p
        for rel in workspace.programs
        if (p := _load_program(repo_path, rel, copybook_lines)) is not None
    ]
    programs_by_name: dict[str, _ProgramRecord] = {}
    for prog in programs:
        programs_by_name.setdefault(prog.name, prog)
        programs_by_name.setdefault(PurePosixPath(prog.path).stem.upper(), prog)

    affected_tracked, affected_reasons, new_record_bytes, affected_fds = (
        _scan_program_layouts(
            programs,
            target_field,
            copybook_filter,
            affected_copy_stems,
            new_pic_info,
            seen_defs,
            seen_shifts,
            seen_redefs,
            definitions,
            offset_shifts,
            redefines_risks,
        )
    )

    req_spec = _effective_req_spec(definitions, new_pic_info)
    truncation_risks: list[dict[str, Any]] = []
    _propagate_call_using(
        programs_by_name,
        affected_tracked,
        affected_reasons,
        target_field,
        int(req_spec["bytes"]),
        new_record_bytes,
        affected_copy_paths,
        truncation_risks,
    )

    seen_moves: set[tuple[str, int, str, str]] = set()
    program_reports: list[dict[str, Any]] = []
    for prog in programs:
        if prog.path not in affected_tracked:
            continue
        tracked = affected_tracked[prog.path]
        _check_move_truncations(
            prog, tracked, req_spec, affected_copy_paths, seen_moves, truncation_risks
        )
        program_reports.append(
            _trace_program_entry(
                repo_path,
                workspace.graph,
                prog,
                tracked,
                affected_reasons.get(prog.path, set()),
                affected_copy_stems,
            )
        )

    jcl_risks = _check_jcl_lrecl_risks(
        repo_path, workspace.jcl, affected_fds, set(programs_by_name.keys())
    )
    ddl_risks = _check_ddl_width_risks(repo_path, workspace.ddl, target_field, req_spec)
    bms_risks = _check_bms_truncation_risks(
        repo_path, workspace.bms, target_field, req_spec
    )

    old_bytes: int | None = int(definitions[0]["bytes"]) if definitions else None
    new_bytes: int | None = (
        int(new_pic_info["bytes"]) if new_pic_info is not None else old_bytes
    )
    delta_bytes = (
        (new_bytes - old_bytes)
        if (old_bytes is not None and new_bytes is not None)
        else 0
    )
    total_risks, severity = _compute_severity(
        redefines_risks,
        truncation_risks,
        jcl_risks,
        ddl_risks,
        bms_risks,
        offset_shifts,
        len(program_reports),
    )

    return {
        "field": target_field,
        "newPic": normalized_new_pic,
        "oldBytes": old_bytes,
        "newBytes": new_bytes,
        "deltaBytes": delta_bytes,
        "definitions": definitions,
        "offsetShifts": offset_shifts,
        "redefinesRisks": redefines_risks,
        "programs": program_reports,
        "truncationRisks": truncation_risks,
        "jclRisks": jcl_risks,
        "ddlRisks": ddl_risks,
        "bmsRisks": bms_risks,
        "summary": {
            "programsAffected": len(program_reports),
            "copybooksAffected": len(affected_copy_paths),
            "totalRisks": total_risks,
            "severity": severity,
        },
    }
