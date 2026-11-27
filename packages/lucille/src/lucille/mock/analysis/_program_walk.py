"""Walking a parsed COBOL program: every paragraph, every nested
statement list, every SELECT and FD record.

These are leaf helpers with no lucille mock imports. `mock_surface` and the
scanners it runs (`cics_handle`, `sql_whenever`, `declaratives`) all need
them, so they live here rather than in `mock_surface`, which the scanners
would otherwise import back (tests/unit/test_layering.py)."""

from __future__ import annotations

import re
from dataclasses import dataclass
from typing import Any

from lucille.cobol.ast import (
    CobolDivision,
    CobolParagraph,
    CobolProgram,
    CobolSection,
    EvaluateStatement,
    IfStatement,
    SelectStatement,
    iter_clause_bodies,
)


def _nested_statement_lists(statement: Any) -> list[list[Any]]:
    """Every non-empty nested statement body of `statement`, in source
    order: IF arms, the inline PERFORM body, every handler clause, every
    EVALUATE / SEARCH WHEN arm and WHEN OTHER. The statement models' one
    walker (`iter_clause_bodies`) decides what counts."""
    return [body.statements for body in iter_clause_bodies(statement)]


def _all_paragraphs(procedure_division: CobolDivision) -> list[CobolParagraph]:
    """Mirrors CoverageAnalyzer._analyze_paragraphs's traversal pattern."""
    paragraphs = list(procedure_division.paragraphs)
    for section in procedure_division._sections.values():
        paragraphs.extend(section.paragraphs)
    return paragraphs


@dataclass(frozen=True)
class FileSelect:
    """What a SELECT says about how a file is read: organization, access
    mode and its keys (uppercased; None/empty when not given)."""

    organization: str | None
    access_mode: str | None
    record_key: str | None
    alternate_keys: tuple[str, ...]
    relative_key: str | None

    @property
    def keyed(self) -> bool:
        """An indexed (KSDS) or relative (RRDS) file a READ without NEXT or
        PREVIOUS reads by key: its access is RANDOM or DYNAMIC."""
        return self.organization in ("INDEXED", "RELATIVE") and (
            self.access_mode in ("RANDOM", "DYNAMIC")
        )


def file_selects(program: CobolProgram) -> dict[str, FileSelect]:
    """Every SELECT of the program, by uppercased file name."""
    selects: dict[str, FileSelect] = {}
    environment = program.get_division("ENVIRONMENT")
    if environment is None:
        return selects
    io_section = environment.get_section_by_name("INPUT-OUTPUT")
    if not isinstance(io_section, CobolSection):
        return selects
    file_control = io_section.get_paragraph_by_name("FILE-CONTROL")
    if file_control is None:
        return selects

    def upper(value: object) -> str | None:
        return str(value).upper() if value else None

    for statement in file_control.statements:
        if not isinstance(statement, SelectStatement) or not statement.file_name:
            continue
        alternates = tuple(
            str(entry.get("key")).upper()
            for entry in getattr(statement, "alternate_keys", None) or []
            if isinstance(entry, dict) and entry.get("key")
        )
        selects[statement.file_name.upper()] = FileSelect(
            organization=upper(getattr(statement, "organization", None)),
            access_mode=upper(getattr(statement, "access_mode", None)),
            record_key=upper(getattr(statement, "record_key", None)),
            alternate_keys=alternates,
            relative_key=upper(getattr(statement, "relative_key", None)),
        )
    return selects


def _fd_records(program: CobolProgram) -> list[tuple[str, str]]:
    """(uppercased record name, uppercased FD file name) for every 01
    declared under an FD/SD."""
    data = program.get_division("DATA")
    if data is None:
        return []
    records: list[tuple[str, str]] = []
    for section in getattr(data, "sections", data.children):
        for item in getattr(section, "children", []):
            if getattr(item, "level", None) != 1:
                continue
            metadata = getattr(item, "_metadata", None) or {}
            file_name = str(metadata.get("fd_file_name") or "").upper()
            name = str(getattr(item, "name", "") or "").upper()
            if file_name and name and name != "FILLER":
                records.append((name, file_name))
    return records


_EXPR_WORD_RE = re.compile(r"[A-Za-z0-9][A-Za-z0-9-]*")
_EXPR_LITERAL_RE = re.compile(r"\"[^\"]*\"|'[^']*'")
_EXPRESSION_ATTRS = (
    "left_operand",
    "right_operand",
    "left_condition",
    "right_condition",
    "operands",
    "condition_tree",
)


def _expression_words(node: Any) -> set[str]:
    """Data names an IF condition / EVALUATE subject or WHEN selector reads
    (uppercased, literals and numbers dropped)."""
    if node is None:
        return set()
    if isinstance(node, str):
        text = _EXPR_LITERAL_RE.sub(" ", node)
        return {w.upper() for w in _EXPR_WORD_RE.findall(text) if not w.isdigit()}
    if isinstance(node, dict):
        return _expression_words(node.get("text") or node.get("value"))
    if isinstance(node, (list, tuple)):
        return set().union(*(_expression_words(item) for item in node))
    words: set[str] = set()
    for attr in _EXPRESSION_ATTRS:
        words |= _expression_words(getattr(node, attr, None))
    metadata = getattr(node, "_metadata", None) or {}
    words |= _expression_words(metadata.get("raw_condition"))
    return words


def _branch_condition_words(statement: Any) -> set[str]:
    if isinstance(statement, IfStatement):
        return _expression_words(getattr(statement, "condition", None))
    if isinstance(statement, EvaluateStatement):
        words = _expression_words(list(getattr(statement, "subjects", None) or []))
        for when in statement.when_clauses or []:
            words |= _expression_words(list(getattr(when, "selectors", None) or []))
        return words
    return set()
