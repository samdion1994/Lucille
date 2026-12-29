"""Formatters for IDENTIFICATION, ENVIRONMENT, and DATA divisions.

Collaborator of :mod:`.formatter`. Every function stays at or below McCabe
complexity 12 and uses :class:`FormatWriter` for column-aware line emission.
"""

from __future__ import annotations

import re
from typing import TYPE_CHECKING, Any

from lucille.core.lines import split_source_lines

from .._vocabulary import FIGURATIVE_CANONICAL
from ..models.data_items import (
    CobolDataItem,
    ConditionNameItem,
    OccursClause,
    RenamesItem,
)
from ..models.program import CobolDivision, CobolSection
from ..models.sql_statements import ExecSQLStatement
from ..models.statements.misc import CopyStatement, SelectStatement

if TYPE_CHECKING:
    from .formatter import FormatWriter

_ANONYMOUS_NAME_RE = re.compile(r"^ANONYMOUS-\d+-\d+$", re.IGNORECASE)

_IO_CONTROL_KEYWORDS: frozenset[str] = frozenset(
    {
        "APPLY",
        "AREA",
        "COMMIT",
        "CONTAINS",
        "EVERY",
        "FILE",
        "FOR",
        "MULTIPLE",
        "OF",
        "ON",
        "POSITION",
        "RECORD",
        "RECORDS",
        "RERUN",
        "SAME",
        "SORT",
        "SORT-MERGE",
        "TAPE",
        "WRITE-ONLY",
    }
)

_REPORT_TYPE_KEYWORDS: frozenset[str] = frozenset(
    {
        "CF",
        "CH",
        "CONTROL",
        "DE",
        "DETAIL",
        "FINAL",
        "FOOTING",
        "HEADING",
        "PAGE",
        "PF",
        "PH",
        "REPORT",
        "RF",
        "RH",
    }
)

_REPORT_POS_KEYWORDS: frozenset[str] = frozenset({"NEXT", "ON", "PAGE", "PLUS"})

_ID_COMMENT_ENTRIES: tuple[tuple[str, str], ...] = (
    ("author", "AUTHOR"),
    ("installation", "INSTALLATION"),
    ("date_written", "DATE-WRITTEN"),
    ("date_compiled", "DATE-COMPILED"),
    ("security", "SECURITY"),
    ("remarks", "REMARKS"),
)

_DATA_SECTION_ORDER: tuple[str, ...] = (
    "FILE",
    "WORKING-STORAGE",
    "LOCAL-STORAGE",
    "LINKAGE",
    "REPORT",
    "SCREEN",
    "COMMUNICATION",
)

_FIGURATIVES: frozenset[str] = frozenset(FIGURATIVE_CANONICAL.keys()) | {
    "NULL",
    "NULLS",
    "ALL",
}


# ---------------------------------------------------------------------------
# IDENTIFICATION DIVISION
# ---------------------------------------------------------------------------


def format_identification_division(
    writer: FormatWriter, division: CobolDivision
) -> None:
    """Emit IDENTIFICATION DIVISION header and paragraphs."""
    unit_kind = str(division.get_metadata("unit_kind") or "PROGRAM").upper()
    if unit_kind in ("FACTORY", "OBJECT"):
        writer.emit_area_a(f"{writer.kw(unit_kind)}.")
        return
    writer.emit_area_a(f"{writer.kw('IDENTIFICATION DIVISION')}.")
    program_id = str(division.get_metadata("program_id") or "")
    _emit_unit_id_entry(writer, division, unit_kind, program_id)

    for meta_key, label in _ID_COMMENT_ENTRIES:
        value = division.get_metadata(meta_key)
        if value:
            text = str(value).strip().rstrip(".")
            writer.emit_area_a(f"{writer.kw(label)}. {text}.")


def _emit_unit_id_entry(
    writer: FormatWriter,
    division: CobolDivision,
    unit_kind: str,
    program_id: str,
) -> None:
    if not program_id:
        return
    if unit_kind == "CLASS":
        header = f"{writer.kw('CLASS-ID')}. {writer.ident(program_id)}"
        inherits = division.get_metadata("inherits")
        if inherits:
            header += f" {writer.kw('INHERITS')} {writer.ident(str(inherits))}"
        writer.emit_area_a(f"{header}.")
        return
    if unit_kind == "METHOD":
        writer.emit_area_a(
            f"{writer.kw('METHOD-ID')}. {writer.quote_literal(program_id)}."
        )
        return
    if unit_kind == "FUNCTION":
        header = f"{writer.kw('FUNCTION-ID')}. {writer.ident(program_id)}"
        ext = division.get_metadata("external_name")
        if ext:
            header += f" {writer.kw('AS')} {writer.quote_literal(str(ext))}"
        writer.emit_area_a(f"{header}.")
        return

    attrs = division.get_metadata("program_attributes") or []
    header = f"{writer.kw('PROGRAM-ID')}. {writer.ident(program_id)}"
    if attrs:
        attr_text = " ".join(writer.kw(str(a)) for a in attrs)
        header += f" {writer.kw('IS')} {attr_text} {writer.kw('PROGRAM')}"
    writer.emit_area_a(f"{header}.")


# ---------------------------------------------------------------------------
# ENVIRONMENT DIVISION
# ---------------------------------------------------------------------------


def format_environment_division(writer: FormatWriter, division: CobolDivision) -> None:
    """Emit ENVIRONMENT DIVISION, CONFIGURATION and INPUT-OUTPUT sections."""
    writer.emit_area_a(f"{writer.kw('ENVIRONMENT DIVISION')}.")
    sections = division._sections
    config = sections.get("CONFIGURATION")
    if config is not None:
        _format_configuration_section(writer, config)
    io_sec = sections.get("INPUT-OUTPUT")
    if io_sec is not None:
        if config is not None:
            writer.blank_line()
        _format_input_output_section(writer, io_sec)


def _format_configuration_section(writer: FormatWriter, section: CobolSection) -> None:
    writer.emit_area_a(f"{writer.kw('CONFIGURATION SECTION')}.")
    src_comp = section.get_metadata("source_computer")
    if isinstance(src_comp, dict) and src_comp.get("text"):
        writer.emit_area_a(
            f"{writer.kw('SOURCE-COMPUTER')}. {writer.expr(str(src_comp['text']))}."
        )
    obj_comp = section.get_metadata("object_computer")
    if isinstance(obj_comp, dict) and obj_comp.get("text"):
        writer.emit_area_a(
            f"{writer.kw('OBJECT-COMPUTER')}. {writer.expr(str(obj_comp['text']))}."
        )
    special = section.get_metadata("special_names")
    if isinstance(special, dict):
        operand_kinds = section.get_metadata("special_names_operand_kinds")
        _format_special_names(
            writer,
            special,
            operand_kinds if isinstance(operand_kinds, dict) else None,
        )
    repo = section.get_metadata("repository")
    if isinstance(repo, dict):
        _format_repository(writer, repo)


def _format_special_names(
    writer: FormatWriter,
    special: dict[str, Any],
    operand_kinds: dict[str, Any] | None = None,
) -> None:
    clauses = _collect_special_names_clauses(writer, special, operand_kinds)
    if not clauses:
        return
    writer.emit_area_a(f"{writer.kw('SPECIAL-NAMES')}.")
    for idx, clause in enumerate(clauses):
        suffix = "." if idx == len(clauses) - 1 else ""
        writer.emit_area_b(f"{clause}{suffix}")


def _collect_special_names_clauses(
    writer: FormatWriter,
    special: dict[str, Any],
    operand_kinds: dict[str, Any] | None = None,
) -> list[str]:
    clauses: list[str] = []
    clauses.extend(_format_special_mnemonics(writer, special))
    clauses.extend(_format_special_currency(writer, special))
    if special.get("decimal_point_is_comma"):
        clauses.append(writer.kw("DECIMAL-POINT IS COMMA"))
    alpha_kinds = (operand_kinds or {}).get("alphabet")
    class_kinds = (operand_kinds or {}).get("class")
    clauses.extend(_format_special_alphabets(writer, special, alpha_kinds))
    clauses.extend(_format_special_classes(writer, special, class_kinds))
    clauses.extend(_format_special_symbolics(writer, special))
    return clauses


def _format_special_mnemonics(
    writer: FormatWriter, special: dict[str, Any]
) -> list[str]:
    out: list[str] = []
    for entry in special.get("mnemonic_definitions") or []:
        env = str(entry.get("environment_name") or "")
        mnem = str(entry.get("mnemonic_name") or "")
        if not env or not mnem:
            continue
        env_up = env.upper()
        if env_up == "STATUS":
            part = f"{writer.kw('CRT STATUS IS')} {writer.ident(mnem)}"
        elif env_up == "CURSOR":
            part = f"{writer.kw('CURSOR IS')} {writer.ident(mnem)}"
        else:
            part = f"{writer.kw(env)} {writer.kw('IS')} {writer.ident(mnem)}"
            if entry.get("on_status"):
                part += (
                    f" {writer.kw('ON STATUS IS')} "
                    f"{writer.ident(str(entry['on_status']))}"
                )
            if entry.get("off_status"):
                part += (
                    f" {writer.kw('OFF STATUS IS')} "
                    f"{writer.ident(str(entry['off_status']))}"
                )
        out.append(part)
    return out


def _format_special_currency(
    writer: FormatWriter, special: dict[str, Any]
) -> list[str]:
    out: list[str] = []
    entries = special.get("currency_signs") or []
    if entries:
        for entry in entries:
            sign = str(entry.get("sign") or "")
            if not sign:
                continue
            part = f"{writer.kw('CURRENCY SIGN IS')} {writer.quote_literal(sign)}"
            pic_sym = entry.get("picture_symbol")
            if pic_sym:
                part += (
                    f" {writer.kw('WITH PICTURE SYMBOL')} "
                    f"{writer.quote_literal(str(pic_sym))}"
                )
            out.append(part)
    elif special.get("currency_sign"):
        sign = str(special["currency_sign"])
        out.append(f"{writer.kw('CURRENCY SIGN IS')} {writer.quote_literal(sign)}")
    return out


def _format_special_alphabets(
    writer: FormatWriter,
    special: dict[str, Any],
    kinds_list: list[list[str]] | None = None,
) -> list[str]:
    out: list[str] = []
    for idx, entry in enumerate(special.get("alphabet_definitions") or []):
        name = str(entry.get("name") or "")
        vals = entry.get("values") or []
        if not name or not vals:
            continue
        kinds = kinds_list[idx] if kinds_list and idx < len(kinds_list) else None
        rendered = _format_special_value_list(writer, vals, kinds)
        out.append(
            f"{writer.kw('ALPHABET')} {writer.ident(name)} {writer.kw('IS')} {rendered}"
        )
    return out


def _format_special_classes(
    writer: FormatWriter,
    special: dict[str, Any],
    kinds_list: list[list[str]] | None = None,
) -> list[str]:
    out: list[str] = []
    for idx, entry in enumerate(special.get("class_definitions") or []):
        name = str(entry.get("name") or "")
        ranges = entry.get("ranges") or []
        if not name or not ranges:
            continue
        kinds = kinds_list[idx] if kinds_list and idx < len(kinds_list) else None
        rendered = _format_special_value_list(writer, ranges, kinds)
        out.append(
            f"{writer.kw('CLASS')} {writer.ident(name)} {writer.kw('IS')} {rendered}"
        )
    return out


def _format_special_symbolics(
    writer: FormatWriter, special: dict[str, Any]
) -> list[str]:
    out: list[str] = []
    for entry in special.get("symbolic_characters") or []:
        name = str(entry.get("name") or "")
        ordinal = entry.get("ordinal")
        if not name or ordinal is None:
            continue
        part = (
            f"{writer.kw('SYMBOLIC CHARACTERS')} {writer.ident(name)} "
            f"{writer.kw('IS')} {ordinal}"
        )
        if entry.get("alphabet"):
            part += f" {writer.kw('IN')} {writer.ident(str(entry['alphabet']))}"
        out.append(part)
    return out


def _format_special_value_list(
    writer: FormatWriter,
    items: list[Any],
    kinds: list[str] | None = None,
) -> str:
    keywords = {
        "THRU",
        "THROUGH",
        "ALSO",
        "EBCDIC",
        "ASCII",
        "NATIVE",
        "STANDARD-1",
        "STANDARD-2",
    }
    parts: list[str] = []
    for idx, raw in enumerate(items):
        s = str(raw)
        up = s.upper()
        kind = kinds[idx] if kinds and idx < len(kinds) else None
        if kind == "string":
            parts.append(writer.quote_literal(s))
        elif kind == "numeric":
            parts.append(s)
        elif up in keywords or up in _FIGURATIVES:
            parts.append(writer.kw(s))
        elif s.isdigit():
            parts.append(s)
        else:
            parts.append(writer.quote_literal(s))
    return " ".join(parts)


def _format_repository(writer: FormatWriter, repo: dict[str, Any]) -> None:
    entries: list[str] = []
    if repo.get("all_intrinsic"):
        entries.append(writer.kw("FUNCTION ALL INTRINSIC"))
    for name in repo.get("intrinsic") or []:
        entries.append(
            f"{writer.kw('FUNCTION')} {writer.ident(str(name))} {writer.kw('INTRINSIC')}"
        )
    for fn in repo.get("functions") or []:
        part = f"{writer.kw('FUNCTION')} {writer.ident(str(fn['name']))}"
        if fn.get("external_name"):
            part += (
                f" {writer.kw('AS')} {writer.quote_literal(str(fn['external_name']))}"
            )
        entries.append(part)
    for cls in repo.get("classes") or []:
        part = f"{writer.kw('CLASS')} {writer.ident(str(cls['name']))}"
        if cls.get("external_name"):
            part += (
                f" {writer.kw('IS')} {writer.quote_literal(str(cls['external_name']))}"
            )
        entries.append(part)
    if not entries:
        return
    writer.emit_area_a(f"{writer.kw('REPOSITORY')}.")
    for idx, entry in enumerate(entries):
        suffix = "." if idx == len(entries) - 1 else ""
        writer.emit_area_b(f"{entry}{suffix}")


def _format_input_output_section(writer: FormatWriter, section: CobolSection) -> None:
    writer.emit_area_a(f"{writer.kw('INPUT-OUTPUT SECTION')}.")
    for para in section.paragraphs:
        if para.paragraph_name.upper() == "FILE-CONTROL" and para.statements:
            writer.emit_area_a(f"{writer.kw('FILE-CONTROL')}.")
            for stmt in para.statements:
                if isinstance(stmt, SelectStatement):
                    _format_select_statement(writer, stmt)
    io_control = section.get_metadata("io_control")
    if isinstance(io_control, (dict, list)) and io_control:
        _format_io_control(writer, io_control)


def _format_io_control_text(writer: FormatWriter, text: str) -> str:
    tokens = text.split()
    styled: list[str] = []
    for tok in tokens:
        if tok.upper() in _IO_CONTROL_KEYWORDS:
            styled.append(writer.kw(tok))
        else:
            styled.append(writer.literal_or_ident(tok))
    return " ".join(styled)


def _format_io_control_dict(
    writer: FormatWriter, io_control: dict[str, Any]
) -> list[str]:
    lines: list[str] = []
    for entry in io_control.get("same_area") or []:
        area = str(entry.get("area") or "").strip()
        files = [writer.ident(str(f)) for f in entry.get("files") or []]
        if files:
            area_kw = f" {writer.kw(area)}" if area else ""
            lines.append(
                f"{writer.kw('SAME')}{area_kw} {writer.kw('AREA FOR')} "
                f"{' '.join(files)}"
            )
    for raw in io_control.get("raw_entries") or []:
        text = str(raw).strip().rstrip(".")
        if text:
            lines.append(_format_io_control_text(writer, text))
    return lines


def _format_io_control_list(writer: FormatWriter, io_control: list[Any]) -> list[str]:
    lines: list[str] = []
    for entry in io_control:
        if isinstance(entry, str):
            text = entry.strip().rstrip(".")
            if text:
                lines.append(_format_io_control_text(writer, text))
            continue
        if not isinstance(entry, dict):
            continue
        text = str(entry.get("text") or "").strip().rstrip(".")
        if text:
            lines.append(_format_io_control_text(writer, text))
        elif str(entry.get("clause") or "").upper() == "SAME":
            area = str(entry.get("area") or "").strip()
            files = [writer.ident(str(f)) for f in entry.get("files") or []]
            if files:
                area_kw = f" {writer.kw(area)}" if area else ""
                lines.append(
                    f"{writer.kw('SAME')}{area_kw} {writer.kw('AREA FOR')} "
                    f"{' '.join(files)}"
                )
    return lines


def _format_io_control(
    writer: FormatWriter, io_control: dict[str, Any] | list[Any]
) -> None:
    lines = (
        _format_io_control_list(writer, io_control)
        if isinstance(io_control, list)
        else _format_io_control_dict(writer, io_control)
    )
    if not lines:
        return
    writer.emit_area_a(f"{writer.kw('I-O-CONTROL')}.")
    for idx, line in enumerate(lines):
        suffix = "." if idx == len(lines) - 1 else ""
        writer.emit_area_b(f"{line}{suffix}")


def _qualified_name(writer: FormatWriter, name: str, qualifiers: list[str]) -> str:
    parts = [writer.ident(name)]
    for q in qualifiers:
        parts.append(f"{writer.kw('OF')} {writer.ident(q)}")
    return " ".join(parts)


def _format_select_statement(writer: FormatWriter, stmt: SelectStatement) -> None:
    opt = f" {writer.kw('OPTIONAL')}" if stmt.is_optional else ""
    head = f"{writer.kw('SELECT')}{opt} {writer.ident(stmt.file_name or '')}"
    clauses = _collect_select_clauses(writer, stmt)
    if not clauses:
        writer.emit_area_b(f"{head}.")
        return
    writer.emit_area_b(f"{head} {clauses[0]}" + ("." if len(clauses) == 1 else ""))
    for idx, clause in enumerate(clauses[1:], start=1):
        suffix = "." if idx == len(clauses) - 1 else ""
        writer.emit_area_b(f"{clause}{suffix}", depth=1)


def _collect_select_clauses(writer: FormatWriter, stmt: SelectStatement) -> list[str]:
    clauses: list[str] = []
    if stmt.assign_using:
        clauses.append(f"{writer.kw('ASSIGN USING')} {writer.ident(stmt.assign_using)}")
    elif stmt.assign_to:
        clauses.append(
            f"{writer.kw('ASSIGN TO')} {writer.literal_or_ident(stmt.assign_to)}"
        )
    if stmt.organization:
        clauses.append(f"{writer.kw('ORGANIZATION IS')} {writer.kw(stmt.organization)}")
    if stmt.access_mode:
        clauses.append(f"{writer.kw('ACCESS MODE IS')} {writer.kw(stmt.access_mode)}")
    clauses.extend(_collect_select_key_clauses(writer, stmt))
    clauses.extend(_collect_select_extra_clauses(writer, stmt))
    return clauses


def _collect_select_key_clauses(
    writer: FormatWriter, stmt: SelectStatement
) -> list[str]:
    clauses: list[str] = []
    if stmt.record_key:
        rk = _qualified_name(writer, stmt.record_key, stmt.record_key_qualifiers)
        part = f"{writer.kw('RECORD KEY IS')} {rk}"
        if stmt.record_key_source:
            part += f" {writer.kw('SOURCE IS')} {writer.ident(stmt.record_key_source)}"
        clauses.append(part)
    for alt in stmt.alternate_keys:
        ak = _qualified_name(writer, str(alt["key"]), alt.get("qualifiers") or [])
        part = f"{writer.kw('ALTERNATE RECORD KEY IS')} {ak}"
        if alt.get("duplicates_allowed"):
            part += f" {writer.kw('WITH DUPLICATES')}"
        if alt.get("password"):
            part += f" {writer.kw('PASSWORD IS')} {writer.ident(str(alt['password']))}"
        clauses.append(part)
    if stmt.relative_key:
        rel = _qualified_name(writer, stmt.relative_key, stmt.relative_key_qualifiers)
        clauses.append(f"{writer.kw('RELATIVE KEY IS')} {rel}")
    if stmt.file_status:
        fs = _qualified_name(writer, stmt.file_status, stmt.file_status_qualifiers)
        part = f"{writer.kw('FILE STATUS IS')} {fs}"
        if stmt.file_status_vsam:
            vsam = _qualified_name(
                writer, stmt.file_status_vsam, stmt.file_status_vsam_qualifiers
            )
            part += f" {vsam}"
        clauses.append(part)
    return clauses


def _collect_select_extra_clauses(
    writer: FormatWriter, stmt: SelectStatement
) -> list[str]:
    clauses: list[str] = []
    if stmt.reserve_areas is not None:
        clauses.append(
            f"{writer.kw('RESERVE')} {stmt.reserve_areas} {writer.kw('AREAS')}"
        )
    if stmt.padding_character:
        clauses.append(
            f"{writer.kw('PADDING CHARACTER IS')} "
            f"{writer.literal_or_ident(stmt.padding_character)}"
        )
    if stmt.record_delimiter:
        clauses.append(
            f"{writer.kw('RECORD DELIMITER IS')} "
            f"{writer.literal_or_ident(stmt.record_delimiter)}"
        )
    if stmt.password:
        clauses.append(f"{writer.kw('PASSWORD IS')} {writer.ident(stmt.password)}")
    if stmt.lock_mode:
        part = f"{writer.kw('LOCK MODE IS')} {writer.kw(stmt.lock_mode)}"
        if stmt.lock_on:
            part += f" {writer.kw('WITH LOCK ON')} {writer.kw(stmt.lock_on)}"
        if stmt.lock_with_rollback:
            part += f" {writer.kw('WITH ROLLBACK')}"
        clauses.append(part)
    if stmt.sharing_mode:
        clauses.append(f"{writer.kw('SHARING WITH')} {writer.kw(stmt.sharing_mode)}")
    return clauses


# ---------------------------------------------------------------------------
# DATA DIVISION
# ---------------------------------------------------------------------------


def format_data_division(writer: FormatWriter, division: CobolDivision) -> None:
    """Emit DATA DIVISION and all present sections."""
    writer.emit_area_a(f"{writer.kw('DATA DIVISION')}.")
    sections = division._sections
    ordered = [name for name in _DATA_SECTION_ORDER if name in sections]
    ordered.extend(name for name in sections if name not in ordered)
    for idx, name in enumerate(ordered):
        if idx > 0:
            writer.blank_line()
        _format_data_section(writer, sections[name])


def _format_data_section(writer: FormatWriter, section: CobolSection) -> None:
    sec_name = (section.section_name or "WORKING-STORAGE").upper()
    writer.emit_area_a(f"{writer.kw(sec_name)} {writer.kw('SECTION')}.")
    if sec_name == "FILE":
        _format_file_section_body(writer, section)
        return
    if sec_name == "REPORT":
        _format_report_section_body(writer, section)
        return
    if sec_name == "SCREEN":
        _format_screen_section_body(writer, section)
        return
    for child in section.children:
        _format_section_child(writer, child)


def _format_report_section_body(writer: FormatWriter, section: CobolSection) -> None:
    current_rd: str | None = None
    for child in section.children:
        if isinstance(child, CobolDataItem) and child.level == 1:
            rd_name = child.get_metadata("rd_report_name")
            if rd_name and str(rd_name) != current_rd:
                if current_rd is not None:
                    writer.blank_line()
                rd_clauses = child.get_metadata("rd_clauses") or {}
                _emit_rd_header(
                    writer,
                    str(rd_name),
                    rd_clauses if isinstance(rd_clauses, dict) else {},
                )
                current_rd = str(rd_name)
        _format_section_child(writer, child)


def _emit_rd_header(
    writer: FormatWriter, rd_name: str, rd_clauses: dict[str, Any]
) -> None:
    head = f"{writer.kw('RD')} {writer.ident(rd_name)}"
    clauses = _collect_rd_clauses(writer, rd_clauses)
    if not clauses:
        writer.emit_area_a(f"{head}.")
        return
    writer.emit_area_a(head)
    for idx, clause in enumerate(clauses):
        suffix = "." if idx == len(clauses) - 1 else ""
        writer.emit_area_b(f"{clause}{suffix}")


def _collect_rd_clauses(writer: FormatWriter, rd_clauses: dict[str, Any]) -> list[str]:
    clauses: list[str] = []
    if rd_clauses.get("is_global"):
        clauses.append(writer.kw("IS GLOBAL"))
    if rd_clauses.get("code") is not None:
        clauses.append(
            f"{writer.kw('CODE IS')} {writer.quote_literal(str(rd_clauses['code']))}"
        )
    controls = rd_clauses.get("controls") or []
    if controls:
        ctrl_names = " ".join(
            writer.kw("FINAL") if str(c).upper() == "FINAL" else writer.ident(str(c))
            for c in controls
        )
        clauses.append(f"{writer.kw('CONTROLS ARE')} {ctrl_names}")
    _append_rd_page_clauses(writer, rd_clauses, clauses)
    return clauses


def _append_rd_page_clauses(
    writer: FormatWriter, rd_clauses: dict[str, Any], clauses: list[str]
) -> None:
    if rd_clauses.get("page_limit") is not None:
        clauses.append(
            f"{writer.kw('PAGE LIMIT IS')} {rd_clauses['page_limit']} "
            f"{writer.kw('LINES')}"
        )
    page_keys = (
        ("heading", "HEADING"),
        ("first_detail", "FIRST DETAIL"),
        ("last_detail", "LAST DETAIL"),
        ("footing", "FOOTING"),
    )
    for key, label in page_keys:
        if rd_clauses.get(key) is not None:
            clauses.append(f"{writer.kw(label)} {rd_clauses[key]}")
    raw = rd_clauses.get("raw") or []
    if raw:
        clauses.append(" ".join(writer.literal_or_ident(str(tok)) for tok in raw))


def _format_screen_section_body(writer: FormatWriter, section: CobolSection) -> None:
    if section.children:
        for child in section.children:
            _format_section_child(writer, child)
        return
    items = section.get_metadata("screen_items") or []
    refs = section.get_metadata("screen_references") or []
    if not items and not refs:
        return
    _emit_screen_metadata_entries(writer, items, refs)


def _group_screen_references(
    items: list[dict[str, Any]], refs: list[dict[str, Any]]
) -> tuple[list[dict[str, Any]], dict[int, list[dict[str, Any]]]]:
    """Attach each screen reference to the preceding screen item by source line."""
    leading: list[dict[str, Any]] = []
    by_item: dict[int, list[dict[str, Any]]] = {}
    if not items:
        return list(refs), by_item
    item_lines = [it.get("line") for it in items]
    for ref in refs:
        ref_line = ref.get("line")
        if ref_line is None:
            by_item.setdefault(len(items) - 1, []).append(ref)
            continue
        owner: int | None = None
        for idx, it_line in enumerate(item_lines):
            if it_line is None or it_line <= ref_line:
                owner = idx
            else:
                break
        if owner is None:
            leading.append(ref)
        else:
            by_item.setdefault(owner, []).append(ref)
    return leading, by_item


def _emit_screen_metadata_entries(
    writer: FormatWriter, items: list[dict[str, Any]], refs: list[dict[str, Any]]
) -> None:
    leading, by_item = _group_screen_references(items, refs)
    for ref in leading:
        _emit_screen_ref_line(writer, level=1, ref=ref, depth=0)
    for idx, item in enumerate(items):
        lvl = int(item.get("level") or 1)
        name = str(item.get("name") or "")
        if not name:
            continue
        text = f"{lvl:02d} {writer.ident(name)}."
        if lvl in (1, 77):
            writer.emit_area_a(text)
        else:
            writer.emit_area_b(text, depth=0)
        sub_lvl = min(49, 5 if lvl == 1 else lvl + 5)
        sub_depth = 0 if lvl == 1 else 1
        for ref in by_item.get(idx, []):
            _emit_screen_ref_line(writer, level=sub_lvl, ref=ref, depth=sub_depth)


def _emit_screen_ref_line(
    writer: FormatWriter, *, level: int, ref: dict[str, Any], depth: int
) -> None:
    clause = str(ref.get("clause") or "USING").strip()
    target = str(ref.get("text") or "").strip()
    if not target:
        return
    line = f"{level:02d} {writer.kw(clause)} {writer.expr(target)}."
    if level in (1, 77):
        writer.emit_area_a(line)
    else:
        writer.emit_area_b(line, depth=depth)


def _format_file_section_body(writer: FormatWriter, section: CobolSection) -> None:
    current_fd: tuple[str, str] | None = None
    emitted_fds: set[str] = set()
    for child in section.children:
        if isinstance(child, CobolDataItem) and child.level == 1:
            fd_name = child.get_metadata("fd_file_name")
            if fd_name:
                fd_type = str(child.get_metadata("fd_record_type") or "FD").upper()
                key = (fd_type, str(fd_name))
                if key != current_fd:
                    if current_fd is not None:
                        writer.blank_line()
                    fd_clauses = child.get_metadata("fd_clauses") or {}
                    _emit_fd_header(writer, fd_type, str(fd_name), fd_clauses)
                    current_fd = key
                    emitted_fds.add(str(fd_name).upper())
        _format_section_child(writer, child)

    report_files = section.get_metadata("report_files") or {}
    by_fd: dict[str, list[str]] = {}
    for rep_name, fd_name in report_files.items():
        if str(fd_name).upper() not in emitted_fds:
            by_fd.setdefault(str(fd_name), []).append(str(rep_name))
    for fd_name, reps in by_fd.items():
        if current_fd is not None or emitted_fds:
            writer.blank_line()
        _emit_fd_header(writer, "FD", fd_name, {"report_names": reps})
        emitted_fds.add(fd_name.upper())


def _emit_fd_header(
    writer: FormatWriter, fd_type: str, fd_name: str, fd_clauses: dict[str, Any]
) -> None:
    head = f"{writer.kw(fd_type)} {writer.ident(fd_name)}"
    clauses = _collect_fd_clauses(writer, fd_clauses)
    if not clauses:
        writer.emit_area_a(f"{head}.")
        return
    writer.emit_area_a(head)
    for idx, clause in enumerate(clauses):
        suffix = "." if idx == len(clauses) - 1 else ""
        writer.emit_area_b(f"{clause}{suffix}")


def _collect_fd_clauses(writer: FormatWriter, fd_clauses: dict[str, Any]) -> list[str]:
    clauses: list[str] = []
    if fd_clauses.get("external"):
        clauses.append(writer.kw("IS EXTERNAL"))
    if fd_clauses.get("global"):
        clauses.append(writer.kw("IS GLOBAL"))
    if isinstance(fd_clauses.get("block_contains"), dict):
        clauses.append(_format_fd_block(writer, fd_clauses["block_contains"]))
    if isinstance(fd_clauses.get("record"), dict):
        clauses.append(_format_fd_record(writer, fd_clauses["record"]))
    if fd_clauses.get("label_records"):
        clauses.append(
            f"{writer.kw('LABEL RECORDS ARE')} "
            f"{writer.kw(str(fd_clauses['label_records']))}"
        )
    if fd_clauses.get("value_of"):
        clauses.append(
            f"{writer.kw('VALUE')} {writer.expr(str(fd_clauses['value_of']))}"
        )
    if fd_clauses.get("data_records"):
        names = " ".join(writer.ident(str(n)) for n in fd_clauses["data_records"])
        clauses.append(f"{writer.kw('DATA RECORDS ARE')} {names}")
    if fd_clauses.get("linage"):
        clauses.append(
            f"{writer.kw('LINAGE')} {writer.expr(str(fd_clauses['linage']))}"
        )
    if fd_clauses.get("code_set"):
        clauses.append(
            f"{writer.kw('CODE-SET IS')} {writer.ident(str(fd_clauses['code_set']))}"
        )
    if fd_clauses.get("recording_mode"):
        clauses.append(
            f"{writer.kw('RECORDING MODE IS')} "
            f"{writer.kw(str(fd_clauses['recording_mode']))}"
        )
    if fd_clauses.get("report_names"):
        names = " ".join(writer.ident(str(n)) for n in fd_clauses["report_names"])
        clauses.append(f"{writer.kw('REPORTS ARE')} {names}")
    return clauses


def _format_fd_block(writer: FormatWriter, block: dict[str, Any]) -> str:
    low = block.get("min")
    high = block.get("max")
    unit = writer.kw(str(block.get("unit") or "CHARACTERS"))
    if low is not None and high is not None:
        return f"{writer.kw('BLOCK CONTAINS')} {low} {writer.kw('TO')} {high} {unit}"
    count = high if high is not None else (low if low is not None else 0)
    return f"{writer.kw('BLOCK CONTAINS')} {count} {unit}"


def _format_fd_record(writer: FormatWriter, rec: dict[str, Any]) -> str:
    low = rec.get("min")
    high = rec.get("max")
    if rec.get("varying"):
        parts = [writer.kw("RECORD IS VARYING IN SIZE")]
        if low is not None:
            parts.append(f"{writer.kw('FROM')} {low}")
        if high is not None:
            parts.append(f"{writer.kw('TO')} {high}")
        parts.append(writer.kw("CHARACTERS"))
        if rec.get("depending_on"):
            parts.append(
                f"{writer.kw('DEPENDING ON')} {writer.ident(str(rec['depending_on']))}"
            )
        return " ".join(parts)
    if low is not None and high is not None:
        return (
            f"{writer.kw('RECORD CONTAINS')} {low} {writer.kw('TO')} {high} "
            f"{writer.kw('CHARACTERS')}"
        )
    size = high if high is not None else (low if low is not None else 0)
    return f"{writer.kw('RECORD CONTAINS')} {size} {writer.kw('CHARACTERS')}"


def _format_section_child(writer: FormatWriter, child: Any) -> None:
    if isinstance(child, CobolDataItem):
        _format_data_item(writer, child, depth=0)
    elif isinstance(child, RenamesItem):
        _format_renames_item(writer, child)
    elif isinstance(child, ExecSQLStatement):
        _format_data_exec_sql(writer, child)
    elif isinstance(child, CopyStatement):
        _format_data_copy(writer, child)


def _format_report_position(writer: FormatWriter, pos: str) -> str:
    tokens = pos.split()
    return " ".join(
        writer.kw(tok) if tok.upper() in _REPORT_POS_KEYWORDS else tok for tok in tokens
    )


def _format_report_type(writer: FormatWriter, raw_type: str) -> str:
    tokens = raw_type.split()
    return " ".join(
        writer.kw(tok) if tok.upper() in _REPORT_TYPE_KEYWORDS else writer.ident(tok)
        for tok in tokens
    )


def _format_report_sum_clause(writer: FormatWriter, entry: dict[str, Any]) -> str:
    operands = [writer.expr(str(op)) for op in entry.get("operands") or []]
    parts = [writer.kw("SUM"), *operands]
    upon = [writer.ident(str(u)) for u in entry.get("upon") or []]
    if upon:
        parts.extend([writer.kw("UPON"), *upon])
    reset_on = entry.get("reset_on")
    if reset_on:
        reset_toks = [
            writer.kw("FINAL") if t.upper() == "FINAL" else writer.ident(t)
            for t in str(reset_on).split()
        ]
        parts.extend([writer.kw("RESET ON"), *reset_toks])
    return " ".join(p for p in parts if p)


def _collect_report_lead_clauses(
    writer: FormatWriter, report_clauses: dict[str, Any]
) -> list[str]:
    clauses: list[str] = []
    if report_clauses.get("type"):
        rtype = _format_report_type(writer, str(report_clauses["type"]))
        clauses.append(f"{writer.kw('TYPE IS')} {rtype}")
    for pos in report_clauses.get("line") or []:
        clauses.append(
            f"{writer.kw('LINE')} {_format_report_position(writer, str(pos))}"
        )
    if report_clauses.get("next_group"):
        ng = _format_report_position(writer, str(report_clauses["next_group"]))
        clauses.append(f"{writer.kw('NEXT GROUP')} {ng}")
    for pos in report_clauses.get("column") or []:
        clauses.append(
            f"{writer.kw('COLUMN')} {_format_report_position(writer, str(pos))}"
        )
    return clauses


def _collect_report_tail_clauses(
    writer: FormatWriter, report_clauses: dict[str, Any]
) -> list[str]:
    clauses: list[str] = []
    if report_clauses.get("source"):
        clauses.append(
            f"{writer.kw('SOURCE')} {writer.expr(str(report_clauses['source']))}"
        )
    for sum_entry in report_clauses.get("sum") or []:
        if isinstance(sum_entry, dict):
            clauses.append(_format_report_sum_clause(writer, sum_entry))
    if report_clauses.get("group_indicate"):
        clauses.append(writer.kw("GROUP INDICATE"))
    if report_clauses.get("present_when"):
        clauses.append(
            f"{writer.kw('PRESENT WHEN')} "
            f"{writer.expr(str(report_clauses['present_when']))}"
        )
    return clauses


def _collect_screen_item_clauses(
    writer: FormatWriter, item: CobolDataItem
) -> list[str]:
    screen = item.get_metadata("screen_clauses")
    if not isinstance(screen, dict):
        return []
    clauses: list[str] = []
    if screen.get("blank_screen"):
        clauses.append(writer.kw("BLANK SCREEN"))
    if screen.get("line") is not None:
        clauses.append(
            f"{writer.kw('LINE')} {writer.literal_or_ident(str(screen['line']))}"
        )
    if screen.get("column") is not None:
        clauses.append(
            f"{writer.kw('COLUMN')} {writer.literal_or_ident(str(screen['column']))}"
        )
    for key, label in (("using", "USING"), ("from", "FROM"), ("to", "TO")):
        if screen.get(key):
            clauses.append(f"{writer.kw(label)} {writer.expr(str(screen[key]))}")
    return clauses


def _format_data_item(writer: FormatWriter, item: CobolDataItem, depth: int) -> None:
    level_str = f"{item.level:02d}"
    parts = [level_str]
    if item.is_filler:
        parts.append(writer.kw("FILLER"))
    elif item.name and not _ANONYMOUS_NAME_RE.match(item.name):
        parts.append(writer.ident(item.name))

    report_raw = item.get_metadata("report_clauses")
    report_clauses = report_raw if isinstance(report_raw, dict) else {}
    if report_clauses:
        parts.extend(_collect_report_lead_clauses(writer, report_clauses))
    parts.extend(_collect_screen_item_clauses(writer, item))
    parts.extend(_collect_data_item_clauses(writer, item))
    if report_clauses:
        parts.extend(_collect_report_tail_clauses(writer, report_clauses))
    text = " ".join(parts) + "."

    if item.level in (1, 77):
        writer.emit_area_a(text)
    else:
        writer.emit_area_b(text, depth=max(0, depth - 1))

    for child in item.children:
        if isinstance(child, ConditionNameItem):
            _format_condition_name(writer, child, depth + 1, parent=item)
        elif isinstance(child, CobolDataItem):
            _format_data_item(writer, child, depth + 1)


def _collect_data_item_clauses(writer: FormatWriter, item: CobolDataItem) -> list[str]:
    clauses: list[str] = []
    if item.redefines:
        clauses.append(f"{writer.kw('REDEFINES')} {writer.ident(item.redefines)}")
    if item.is_external:
        clauses.append(writer.kw("IS EXTERNAL"))
    if item.is_global:
        clauses.append(writer.kw("IS GLOBAL"))
    if item.is_volatile:
        clauses.append(writer.kw("VOLATILE"))
    if item.group_usage:
        clauses.append(f"{writer.kw('GROUP-USAGE IS')} {writer.kw(item.group_usage)}")
    if item.picture_clause is not None:
        pic = f"{writer.kw('PIC')} {item.picture_clause.pattern}"
        if item.byte_length is not None:
            pic += f" {writer.kw('BYTE-LENGTH')} {item.byte_length}"
        clauses.append(pic)
    if item.is_dynamic_length:
        dyn = writer.kw("DYNAMIC LENGTH")
        if item.dynamic_length_limit is not None:
            dyn += f" {writer.kw('LIMIT')} {item.dynamic_length_limit}"
        clauses.append(dyn)
    clauses.extend(_collect_data_item_tail_clauses(writer, item))
    return clauses


def _collect_data_item_tail_clauses(
    writer: FormatWriter, item: CobolDataItem
) -> list[str]:
    clauses: list[str] = []
    usage = _format_usage_clause(writer, item)
    if usage:
        clauses.append(usage)
    if item.sign_clause:
        clauses.append(f"{writer.kw('SIGN IS')} {writer.kw(item.sign_clause)}")
    if item.synchronized:
        clauses.append(writer.kw("SYNCHRONIZED"))
    if item.justified:
        clauses.append(writer.kw("JUSTIFIED RIGHT"))
    if item.blank_when_zero:
        clauses.append(writer.kw("BLANK WHEN ZERO"))
    if item.occurs_clause is not None:
        clauses.append(_format_occurs_clause(writer, item.occurs_clause))
    if item.value_clause is not None:
        clauses.append(
            f"{writer.kw('VALUE')} {writer.literal_or_ident(item.value_clause)}"
        )
    return clauses


def _format_usage_clause(writer: FormatWriter, item: CobolDataItem) -> str | None:
    usage = (item.usage or "").strip()
    if not usage:
        return None
    if not item.usage_explicit:
        return None
    if usage.upper() == "OBJECT REFERENCE":
        part = writer.kw("USAGE OBJECT REFERENCE")
        if item.object_class:
            part += f" {writer.ident(item.object_class)}"
        return part
    part = f"{writer.kw('USAGE')} {writer.kw(usage)}"
    if item.usage_unsigned:
        part += f" {writer.kw('UNSIGNED')}"
    return part


def _format_occurs_clause(writer: FormatWriter, occurs: OccursClause) -> str:
    parts = [writer.kw("OCCURS")]
    if occurs.is_unbounded:
        parts.append(writer.kw("UNBOUNDED"))
    elif (
        occurs.depending_on
        and occurs.min_times is not None
        and occurs.max_times is not None
    ):
        parts.append(f"{occurs.min_times} {writer.kw('TO')} {occurs.max_times}")
        parts.append(writer.kw("TIMES"))
    elif occurs.times is not None:
        parts.append(f"{occurs.times} {writer.kw('TIMES')}")

    if occurs.depending_on:
        dep = _qualified_name(
            writer, occurs.depending_on, occurs.depending_on_qualifiers
        )
        parts.append(f"{writer.kw('DEPENDING ON')} {dep}")

    for kc in occurs.key_clauses:
        direction = writer.kw(str(kc.get("direction") or "ASCENDING"))
        keys = " ".join(writer.ident(str(k)) for k in kc.get("keys") or [])
        if keys:
            parts.append(f"{direction} {writer.kw('KEY IS')} {keys}")

    indexes = occurs.index_names or ([occurs.indexed_by] if occurs.indexed_by else [])
    if indexes:
        idx_text = " ".join(writer.ident(str(i)) for i in indexes)
        parts.append(f"{writer.kw('INDEXED BY')} {idx_text}")

    return " ".join(parts)


_NUMERIC_USAGES: frozenset[str] = frozenset(
    {
        "COMP",
        "COMP-1",
        "COMP-2",
        "COMP-3",
        "COMP-4",
        "COMP-5",
        "BINARY",
        "PACKED-DECIMAL",
    }
)


def _infer_false_value_kind(
    item: ConditionNameItem, parent: CobolDataItem | None
) -> str | None:
    if item.false_value is not None and item.false_value.upper() in _FIGURATIVES:
        return "figurative"
    if parent is not None:
        pic = parent.picture_clause
        if pic is not None:
            return (
                "numeric"
                if (pic.total_digits is not None and not pic.is_edited)
                else "string"
            )
        if parent.usage and parent.usage.upper() in _NUMERIC_USAGES:
            return "numeric"
        return "string"
    if item.value_kinds and item.value_kinds[0] in ("string", "numeric"):
        return item.value_kinds[0]
    return None


def _format_condition_name(
    writer: FormatWriter,
    item: ConditionNameItem,
    depth: int,
    *,
    parent: CobolDataItem | None = None,
) -> None:
    val_parts: list[str] = []
    kinds = item.value_kinds
    for idx, raw_val in enumerate(item.values):
        kind = kinds[idx] if idx < len(kinds) else None
        val_parts.append(_format_condition_value(writer, raw_val, kind))
    kw_val = writer.kw("VALUES ARE") if len(val_parts) > 1 else writer.kw("VALUE")
    body = f"88 {writer.ident(item.name)} {kw_val} {' '.join(val_parts)}"
    if item.false_value is not None:
        false_kind = item.get_metadata("false_value_kind")
        if not isinstance(false_kind, str):
            false_kind = _infer_false_value_kind(item, parent)
        false_lit = _format_condition_literal(writer, item.false_value, false_kind)
        body += f" {writer.kw('WHEN SET TO FALSE')} {false_lit}"
    writer.emit_area_b(f"{body}.", depth=max(0, depth - 1))


def _format_condition_value(writer: FormatWriter, raw: str, kind: str | None) -> str:
    upper = raw.upper()
    for prefix in ("THROUGH:", "THRU:"):
        if upper.startswith(prefix):
            end_val = raw[len(prefix) :]
            return f"{writer.kw('THRU')} {_format_condition_literal(writer, end_val, kind)}"
    return _format_condition_literal(writer, raw, kind)


def _format_condition_literal(
    writer: FormatWriter, value: str, kind: str | None
) -> str:
    if kind == "string":
        return writer.quote_literal(value)
    if kind == "figurative":
        return writer.kw(value)
    if kind == "all":
        inner = value[4:].strip() if value.upper().startswith("ALL ") else value
        return f"{writer.kw('ALL')} {writer.quote_literal(inner)}"
    if kind == "numeric":
        return writer._format_number(value)
    if value.upper() in _FIGURATIVES:
        return writer.kw(value)
    if _looks_numeric(value):
        return writer._format_number(value)
    return writer.quote_literal(value)


def _looks_numeric(value: str) -> bool:
    s = value.strip()
    if not s:
        return False
    if s[0] in ("+", "-"):
        s = s[1:]
    return bool(s) and s.replace(".", "", 1).isdigit()


def _format_renames_item(writer: FormatWriter, item: RenamesItem) -> None:
    src = _qualified_name(writer, item.renames_from, item.renames_from_qualifiers)
    text = f"66 {writer.ident(item.name)} {writer.kw('RENAMES')} {src}"
    if item.renames_through:
        thru = _qualified_name(
            writer, item.renames_through, item.renames_through_qualifiers
        )
        text += f" {writer.kw('THRU')} {thru}"
    writer.emit_area_a(f"{text}.")


def _format_data_exec_sql(writer: FormatWriter, stmt: ExecSQLStatement) -> None:
    iface = str(stmt.get_metadata("interface") or "SQL").upper()
    writer.emit_area_b(f"{writer.kw('EXEC')} {writer.kw(iface)}")
    sql_lines = split_source_lines(stmt.sql_text or "")
    writer.emit_raw_block_lines(sql_lines, depth=1)
    writer.emit_area_b(f"{writer.kw('END-EXEC')}.")


def _format_data_copy(writer: FormatWriter, stmt: CopyStatement) -> None:
    parts = [writer.kw("COPY"), writer.ident(stmt.copybook_name or "")]
    if stmt.library_name:
        parts.append(f"{writer.kw('OF')} {writer.ident(stmt.library_name)}")
    if stmt.suppressions:
        parts.append(writer.kw("SUPPRESS"))
    if stmt.replacements:
        rep_parts = [
            f"{r.get('old', '')} {writer.kw('BY')} {r.get('new', '')}"
            for r in stmt.replacements
        ]
        parts.append(f"{writer.kw('REPLACING')} {' '.join(rep_parts)}")
    writer.emit_area_b(" ".join(parts) + ".")
