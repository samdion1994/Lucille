"""AST + XREF + lexer symbol rename planner and applier for COBOL.

Combines :class:`~.xref.XrefAnalyzer` symbol resolution with
:class:`~lucille.cobol.lexer.CobolLexer` token coordinates to rename a
data item, condition name, paragraph, section, or file across a single
COBOL source file without touching comments, string literals, or unrelated
namespaces.

Safety guards (any failure produces an error in :attr:`RenamePlan.errors`
and :func:`apply_rename` refuses to run):

* Invalid COBOL user-defined word (must be 1-30 characters, letters/digits/
  hyphens, containing at least one letter, no leading/trailing/doubled hyphen).
* Reserved word, figurative constant, intrinsic function, special register, or
  ``FILLER``.
* Symbol not declared in the program, or identical ``old_name`` / ``new_name``.
* Ambiguous or duplicate declarations (multiple matching entries or listed in
  ``XrefReport.duplicate_declarations``).
* Name collision with an existing declared or undefined-referenced symbol.
* Copybook-origin declaration or reference (when ``source_map`` is provided).
* Fixed-format column-72 overflow after applying all edits on a line
  (preserving columns 1-6 and columns 73-80).
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from lucille.core.lines import split_source_lines

from .._source_directive import free_format_flags
from .._source_text.columns import (
    ALL_COMMENT_INDICATORS,
    TEXT_END_COL,
    TEXT_START_COL,
    indicator,
)
from .._source_text.source_format import detect_fixed_format
from ..dialects.ibm_enterprise import IBMEnterpriseCobol
from ..lexer import CobolLexer, Token, TokenType
from ..models.program import CobolProgram
from ..preprocess import strip_compiler_directives
from .xref import (
    KIND_CONDITION_NAME,
    KIND_DATA_ITEM,
    KIND_FILE,
    KIND_PARAGRAPH,
    KIND_SECTION,
    XrefAnalyzer,
    XrefEntry,
    XrefReport,
    is_special_register,
)

#: Allowed ``--kind`` choices for :func:`plan_rename`.
RENAME_KINDS: tuple[str, ...] = (
    "auto",
    "data-item",
    "paragraph",
    "section",
    "file",
)

_KIND_FILTER_MAP: dict[str, frozenset[str]] = {
    "auto": frozenset(
        {
            KIND_DATA_ITEM,
            KIND_CONDITION_NAME,
            KIND_PARAGRAPH,
            KIND_SECTION,
            KIND_FILE,
        }
    ),
    "data-item": frozenset({KIND_DATA_ITEM, KIND_CONDITION_NAME}),
    "condition-name": frozenset({KIND_CONDITION_NAME}),
    "paragraph": frozenset({KIND_PARAGRAPH}),
    "section": frozenset({KIND_SECTION}),
    "file": frozenset({KIND_FILE}),
}

_MAX_COBOL_WORD_LEN = 30
_COBOL_IDENTIFIER_RE = re.compile(
    r"^(?=[A-Za-z0-9-]*[A-Za-z])[A-Za-z0-9]+(?:-[A-Za-z0-9]+)*$"
)

_RESERVED_WORDS: frozenset[str] = (
    frozenset(CobolLexer.KEYWORDS)
    | frozenset(CobolLexer.FIGURATIVE_CONSTANTS)
    | frozenset(IBMEnterpriseCobol.IBM_INTRINSIC_FUNCTIONS)
    | frozenset({"FILLER"})
)

_TRIVIAL_TOKENS: frozenset[TokenType] = frozenset(
    {
        TokenType.COMMENT,
        TokenType.COMMENT_ENTRY,
        TokenType.WHITESPACE,
        TokenType.NEWLINE,
        TokenType.CONTINUATION,
        TokenType.EOF,
    }
)

_DIVISION_TOKEN_MAP: dict[TokenType, str] = {
    TokenType.IDENTIFICATION_DIVISION: "IDENTIFICATION",
    TokenType.ENVIRONMENT_DIVISION: "ENVIRONMENT",
    TokenType.DATA_DIVISION: "DATA",
    TokenType.PROCEDURE_DIVISION: "PROCEDURE",
}

_PROC_PREFIX_WORDS: frozenset[str] = frozenset(
    {"PERFORM", "THRU", "THROUGH", "GO", "GOTO", "PROCEED", "ALTER"}
)
_FILE_OP_WORDS: frozenset[str] = frozenset(
    {"OPEN", "CLOSE", "READ", "START", "DELETE", "RETURN", "SORT", "MERGE"}
)
_OPEN_MODE_WORDS: frozenset[str] = frozenset({"INPUT", "OUTPUT", "I-O", "EXTEND"})
_FILE_CLOSE_CLAUSE_WORDS: frozenset[str] = frozenset(
    {"REEL", "UNIT", "FOR", "REMOVAL", "WITH", "NO", "REWIND", "LOCK"}
)
_DATA_LEVEL_RE = re.compile(r"^(?:0?[1-9]|[1-4]\d|66|77|88)$")


@dataclass(frozen=True)
class RenameEdit:
    """One token-level replacement planned by :func:`plan_rename` (1-based)."""

    line: int
    start_col: int
    end_col: int
    old_text: str
    new_text: str
    role: str

    def to_dict(self) -> dict[str, Any]:
        return {
            "line": self.line,
            "start_col": self.start_col,
            "end_col": self.end_col,
            "old_text": self.old_text,
            "new_text": self.new_text,
            "role": self.role,
        }


@dataclass
class RenamePlan:
    """Planned symbol rename, including any refusal errors and caveats."""

    old_name: str
    new_name: str
    kind: str | None = None
    edits: list[RenameEdit] = field(default_factory=list)
    errors: list[str] = field(default_factory=list)
    caveats: list[str] = field(default_factory=list)
    fixed_format: bool = True

    @property
    def ok(self) -> bool:
        return not self.errors and bool(self.edits)

    def to_dict(self) -> dict[str, Any]:
        return {
            "ok": self.ok,
            "old_name": self.old_name,
            "new_name": self.new_name,
            "kind": self.kind,
            "edit_count": len(self.edits),
            "edits": [edit.to_dict() for edit in self.edits],
            "errors": list(self.errors),
            "caveats": list(self.caveats),
        }


@dataclass(frozen=True)
class _TaggedToken:
    token: Token
    division: str
    in_exec: bool
    exec_kind: str | None = None
    exec_paren_depth: int = 0


def _same_file(first: str, second: str) -> bool:
    try:
        return Path(first).resolve() == Path(second).resolve()
    except OSError:
        return first == second


def _validate_new_name(old_name: str, new_name: str) -> str | None:
    stripped_old = old_name.strip()
    stripped_new = new_name.strip()
    if not stripped_old:
        return "old symbol name must not be empty"
    if not stripped_new:
        return "new symbol name must not be empty"
    if len(stripped_new) > _MAX_COBOL_WORD_LEN:
        return (
            f"'{stripped_new}' exceeds the {_MAX_COBOL_WORD_LEN}-character "
            "COBOL user-defined word limit"
        )
    if not _COBOL_IDENTIFIER_RE.match(stripped_new):
        return (
            f"'{stripped_new}' is not a valid COBOL identifier "
            "(letters, digits, and internal hyphens, with at least one letter)"
        )
    upper_new = stripped_new.upper()
    if upper_new in _RESERVED_WORDS or is_special_register(upper_new):
        return f"'{stripped_new}' is a COBOL reserved word or special register"
    if upper_new == stripped_old.upper():
        return f"new name '{stripped_new}' is identical to '{stripped_old}'"
    return None


def _namespace_of(kind: str) -> str:
    if kind in (KIND_PARAGRAPH, KIND_SECTION):
        return "procedure"
    if kind == KIND_FILE:
        return "file"
    return "data"


def _resolve_target_entry(
    xref: XrefReport, old_name: str, kind: str
) -> tuple[XrefEntry | None, str | None]:
    allowed = _KIND_FILTER_MAP.get(kind)
    if allowed is None:
        return (
            None,
            f"unknown rename kind {kind!r} (expected one of {', '.join(RENAME_KINDS)})",
        )
    old_upper = old_name.strip().upper()
    declared = [
        e
        for e in xref.entries
        if e.name.upper() == old_upper
        and e.definition is not None
        and e.kind in allowed
    ]
    if not declared:
        return (
            None,
            f"symbol '{old_name}' is not declared in this program (kind={kind})",
        )
    if len(declared) > 1:
        kinds = sorted({e.kind for e in declared})
        if len(kinds) > 1 and kind == "auto":
            return (
                None,
                f"ambiguous symbol '{old_name}': declared as {', '.join(kinds)}; "
                "pass --kind to disambiguate",
            )
        return (
            None,
            f"ambiguous symbol '{old_name}': multiple declarations found "
            f"({len(declared)} entries)",
        )
    entry = declared[0]
    if old_upper in {dup.upper() for dup in xref.duplicate_declarations}:
        return (
            None,
            f"ambiguous symbol '{old_name}': declared more than once in the same namespace",
        )
    return entry, None


def _check_collision(xref: XrefReport, target: XrefEntry, new_name: str) -> str | None:
    new_upper = new_name.strip().upper()
    target_ns = _namespace_of(target.kind)
    for existing in xref.entries:
        if existing.name.upper() != new_upper or existing.definition is None:
            continue
        existing_ns = _namespace_of(existing.kind)
        if existing_ns == target_ns or {existing_ns, target_ns} == {"file", "data"}:
            return (
                f"collision: '{new_name}' already exists as a {existing.kind} "
                f"at line {existing.definition.line}"
            )
    if new_upper in {u.upper() for u in xref.undefined}:
        return f"collision: '{new_name}' is already referenced as an undefined symbol"
    return None


def _primary_source_file(
    source_file: str | None, source_map: dict[int, tuple[str, int]] | None
) -> str | None:
    if source_file:
        return source_file
    if not source_map:
        return None
    first_line = min(source_map)
    return source_map[first_line][0]


def _check_copybook_origin(
    entry: XrefEntry,
    source_map: dict[int, tuple[str, int]] | None,
    source_file: str | None,
) -> str | None:
    if not source_map:
        return None
    primary = _primary_source_file(source_file, source_map)
    if primary is None:
        return None
    if entry.definition is not None:
        origin = source_map.get(entry.definition.line)
        if origin is not None and not _same_file(origin[0], primary):
            return (
                f"symbol '{entry.name}' is declared in copybook {origin[0]}; "
                "refusing single-file rename"
            )
    for ref in entry.references:
        origin = source_map.get(ref.location.line)
        if origin is not None and not _same_file(origin[0], primary):
            return (
                f"symbol '{entry.name}' is referenced in copybook {origin[0]}; "
                "refusing single-file rename"
            )
    return None


def _lex_with_format(lines: list[str], fixed_lines: list[bool]) -> list[Token]:
    if not lines:
        return []
    if all(fixed_lines):
        tokens = CobolLexer("\n".join(lines), free_form=False).tokenize()
        return [
            tok
            for tok in tokens
            if tok.type not in _TRIVIAL_TOKENS
            and not (
                1 <= tok.location.line <= len(lines)
                and indicator(lines[tok.location.line - 1]) in ALL_COMMENT_INDICATORS
            )
        ]
    if not any(fixed_lines):
        return [
            tok
            for tok in CobolLexer("\n".join(lines), free_form=True).tokenize()
            if tok.type not in _TRIVIAL_TOKENS
        ]
    out: list[Token] = []
    for index, line in enumerate(lines):
        if fixed_lines[index]:
            if indicator(line) in ALL_COMMENT_INDICATORS:
                continue
            code = line[TEXT_START_COL - 1 : TEXT_END_COL]
            for tok in CobolLexer(code, free_form=True).tokenize():
                if tok.type in _TRIVIAL_TOKENS:
                    continue
                tok.location.line = index + 1
                tok.location.column += TEXT_START_COL - 1
                out.append(tok)
        else:
            for tok in CobolLexer(line, free_form=True).tokenize():
                if tok.type in _TRIVIAL_TOKENS:
                    continue
                tok.location.line = index + 1
                out.append(tok)
    return out


def _tag_tokens(tokens: list[Token]) -> list[_TaggedToken]:
    division = "IDENTIFICATION"
    in_exec = False
    exec_kind: str | None = None
    paren_depth = 0
    tagged: list[_TaggedToken] = []
    for tok in tokens:
        if tok.type in _DIVISION_TOKEN_MAP:
            division = _DIVISION_TOKEN_MAP[tok.type]
        elif tok.type == TokenType.EXEC:
            in_exec = True
            exec_kind = None
            paren_depth = 0
        elif tok.type == TokenType.END_EXEC:
            in_exec = False
            exec_kind = None
            paren_depth = 0
        elif in_exec:
            if exec_kind is None:
                exec_kind = tok.value.upper()
            elif tok.type == TokenType.LEFT_PAREN:
                paren_depth += 1
            elif tok.type == TokenType.RIGHT_PAREN:
                paren_depth = max(0, paren_depth - 1)
        tagged.append(_TaggedToken(tok, division, in_exec, exec_kind, paren_depth))
    return tagged


def _should_skip_token(tagged: list[_TaggedToken], idx: int) -> bool:
    item = tagged[idx]
    tok = item.token
    if tok.type == TokenType.STRING_LITERAL:
        return True
    if item.division == "IDENTIFICATION":
        return True
    prev_tok = tagged[idx - 1].token if idx > 0 else None
    if prev_tok is None:
        return False
    prev_up = prev_tok.value.upper()
    if prev_tok.type == TokenType.COPY:
        return True
    if prev_up == "ASSIGN":
        return True
    if prev_up == "TO" and idx >= 2 and tagged[idx - 2].token.value.upper() == "ASSIGN":
        return True
    return False


def _is_procedure_header(tagged: list[_TaggedToken], idx: int, kind: str) -> bool:
    if tagged[idx].division != "PROCEDURE" or tagged[idx].in_exec:
        return False
    prev_tok = tagged[idx - 1].token if idx > 0 else None
    next_tok = tagged[idx + 1].token if idx + 1 < len(tagged) else None
    if next_tok is None:
        return False
    if kind == KIND_SECTION:
        return next_tok.value.upper() == "SECTION"
    if next_tok.type != TokenType.PERIOD:
        return False
    return prev_tok is not None and prev_tok.type == TokenType.PERIOD


def _is_procedure_reference(tagged: list[_TaggedToken], idx: int, kind: str) -> bool:
    if tagged[idx].division != "PROCEDURE":
        return False
    prev_tok = tagged[idx - 1].token if idx > 0 else None
    next_tok = tagged[idx + 1].token if idx + 1 < len(tagged) else None
    if prev_tok is None:
        return False
    prev_up = prev_tok.value.upper()
    if (
        prev_up == "PERFORM"
        and next_tok is not None
        and next_tok.value.upper() == "TIMES"
    ):
        return False
    if prev_up in _PROC_PREFIX_WORDS:
        return True
    if prev_up == "TO":
        return _preceded_by_goto_or_proceed(tagged, idx - 1)
    if prev_up in ("PROCEDURE", "IS"):
        return _preceded_by_sort_procedure(tagged, idx - 1)
    if kind == KIND_SECTION and prev_up in ("OF", "IN"):
        return _is_qualified_procedure_target(tagged, idx - 1)
    return _in_goto_target_list(tagged, idx)


def _preceded_by_goto_or_proceed(tagged: list[_TaggedToken], to_idx: int) -> bool:
    if to_idx <= 0:
        return False
    before = tagged[to_idx - 1].token.value.upper()
    return before in ("GO", "PROCEED")


def _preceded_by_sort_procedure(tagged: list[_TaggedToken], prev_idx: int) -> bool:
    if tagged[prev_idx].token.value.upper() == "IS":
        prev_idx -= 1
    if prev_idx <= 0 or tagged[prev_idx].token.value.upper() != "PROCEDURE":
        return False
    before = tagged[prev_idx - 1].token.value.upper()
    return before in ("INPUT", "OUTPUT", "PROCESSING")


def _is_qualified_procedure_target(tagged: list[_TaggedToken], of_idx: int) -> bool:
    if of_idx < 2:
        return False
    return _is_procedure_reference(tagged, of_idx - 1, KIND_PARAGRAPH)


def _in_goto_target_list(tagged: list[_TaggedToken], idx: int) -> bool:
    """True when *idx* is a later paragraph in ``GO TO P1 P2 ... DEPENDING``."""
    probe = idx - 1
    while probe >= 0 and tagged[probe].token.type == TokenType.IDENTIFIER:
        probe -= 1
    if probe < 0:
        return False
    head = tagged[probe].token.value.upper()
    if head in ("GO", "GOTO"):
        return True
    return head == "TO" and _preceded_by_goto_or_proceed(tagged, probe)


def _is_file_definition(tagged: list[_TaggedToken], idx: int) -> bool:
    prev_tok = tagged[idx - 1].token if idx > 0 else None
    if prev_tok is None:
        return False
    prev_up = prev_tok.value.upper()
    div = tagged[idx].division
    if div == "ENVIRONMENT":
        if prev_up == "SELECT":
            return True
        return (
            prev_up == "OPTIONAL"
            and idx >= 2
            and tagged[idx - 2].token.value.upper() == "SELECT"
        )
    if div == "DATA":
        return prev_up in ("FD", "SD")
    return False


def _is_file_reference(tagged: list[_TaggedToken], idx: int) -> bool:
    prev_tok = tagged[idx - 1].token if idx > 0 else None
    if prev_tok is None or tagged[idx].in_exec:
        return False
    prev_up = prev_tok.value.upper()
    if prev_up in _FILE_OP_WORDS or prev_up in _OPEN_MODE_WORDS:
        return _in_file_statement_head(tagged, idx)
    if prev_up in ("USING", "GIVING"):
        return _in_sort_or_merge_file_clause(tagged, idx - 1)
    if prev_up == "ON":
        return idx >= 2 and tagged[idx - 2].token.value.upper() in (
            "EXCEPTION",
            "ERROR",
            "STANDARD",
            "PROCEDURE",
        )
    return _in_open_or_close_file_list(tagged, idx)


def _in_file_statement_head(tagged: list[_TaggedToken], idx: int) -> bool:
    if tagged[idx].division != "PROCEDURE":
        return False
    prev_up = tagged[idx - 1].token.value.upper()
    if prev_up in _FILE_OP_WORDS:
        return True
    probe = idx - 1
    while probe >= 0 and tagged[probe].division == "PROCEDURE":
        word = tagged[probe].token.value.upper()
        if word == "OPEN":
            return True
        if word in _OPEN_MODE_WORDS or tagged[probe].token.type == TokenType.IDENTIFIER:
            probe -= 1
            continue
        return False
    return False


def _in_open_or_close_file_list(tagged: list[_TaggedToken], idx: int) -> bool:
    if tagged[idx].division != "PROCEDURE":
        return False
    probe = idx - 1
    while probe >= 0 and tagged[probe].division == "PROCEDURE":
        tok = tagged[probe].token
        word = tok.value.upper()
        if word in ("OPEN", "CLOSE"):
            return True
        if (
            tok.type == TokenType.IDENTIFIER
            or word in _OPEN_MODE_WORDS
            or word in _FILE_CLOSE_CLAUSE_WORDS
        ):
            probe -= 1
            continue
        return False
    return False


def _in_sort_or_merge_file_clause(tagged: list[_TaggedToken], clause_idx: int) -> bool:
    probe = clause_idx - 1
    while probe >= 0 and tagged[probe].division == "PROCEDURE":
        tok = tagged[probe].token
        if tok.type == TokenType.PERIOD:
            return False
        word = tok.value.upper()
        if word in ("SORT", "MERGE"):
            return True
        if word in ("CALL", "ENTRY", "DIVISION"):
            return False
        probe -= 1
    return False


def _is_data_definition(tagged: list[_TaggedToken], idx: int) -> bool:
    if tagged[idx].division != "DATA" or idx == 0:
        return False
    prev_tok = tagged[idx - 1].token
    if prev_tok.type == TokenType.LEVEL_NUMBER:
        return True
    if prev_tok.type == TokenType.NUMERIC_LITERAL and _DATA_LEVEL_RE.match(
        prev_tok.value
    ):
        return True
    return _in_indexed_by_list(tagged, idx)


def _in_indexed_by_list(tagged: list[_TaggedToken], idx: int) -> bool:
    probe = idx - 1
    while probe >= 0 and tagged[probe].token.type in (
        TokenType.IDENTIFIER,
        TokenType.COMMA,
    ):
        probe -= 1
    if probe >= 0 and tagged[probe].token.value.upper() == "BY":
        probe -= 1
    return probe >= 0 and tagged[probe].token.value.upper() == "INDEXED"


_EXEC_PAREN_KINDS: frozenset[str] = frozenset({"CICS", "DLI", "IMS"})
_CICS_TRANSLATOR_FUNCS: frozenset[str] = frozenset({"DFHRESP", "DFHVALUE"})


def _is_sql_host_var(tagged: list[_TaggedToken], idx: int) -> bool:
    """True when *idx* inside EXEC SQL is a ``:HOST`` or ``:STRUCT.FIELD`` ref."""
    probe = idx - 1
    while probe >= 0 and tagged[probe].in_exec:
        prev = tagged[probe].token
        if prev.type == TokenType.COLON:
            return True
        if prev.type == TokenType.PERIOD and probe >= 1:
            probe -= 1
            if tagged[probe].token.type == TokenType.IDENTIFIER:
                probe -= 1
                continue
        return False
    return False


def _in_cics_translator_func(tagged: list[_TaggedToken], idx: int) -> bool:
    return (
        idx >= 2
        and tagged[idx - 1].token.type == TokenType.LEFT_PAREN
        and tagged[idx - 2].token.value.upper() in _CICS_TRANSLATOR_FUNCS
    )


def _is_exec_data_reference(tagged: list[_TaggedToken], idx: int) -> bool:
    """True when an EXEC block token is a COBOL data-item operand."""
    item = tagged[idx]
    if item.exec_kind == "SQL":
        return _is_sql_host_var(tagged, idx)
    if item.exec_kind in _EXEC_PAREN_KINDS:
        return item.exec_paren_depth > 0 and not _in_cics_translator_func(tagged, idx)
    return False


def _classify_token(
    tagged: list[_TaggedToken], idx: int, target_kind: str
) -> str | None:
    """Return ``'definition'``, ``'reference'``, or ``None`` if wrong namespace."""
    if target_kind in (KIND_PARAGRAPH, KIND_SECTION):
        if _is_procedure_header(tagged, idx, target_kind):
            return "definition"
        if _is_procedure_reference(tagged, idx, target_kind):
            return "reference"
        return None
    if target_kind == KIND_FILE:
        if _is_file_definition(tagged, idx):
            return "definition"
        if _is_file_reference(tagged, idx):
            return "reference"
        return None
    # Data item or level-88 condition name.
    if tagged[idx].in_exec:
        return "reference" if _is_exec_data_reference(tagged, idx) else None
    if _is_data_definition(tagged, idx):
        return "definition"
    if _is_procedure_header(tagged, idx, KIND_PARAGRAPH) or _is_procedure_header(
        tagged, idx, KIND_SECTION
    ):
        return None
    if _is_procedure_reference(tagged, idx, KIND_PARAGRAPH):
        return None
    if _is_file_definition(tagged, idx) or _is_file_reference(tagged, idx):
        return None
    return "reference"


def _mapped_line(
    expanded_line: int, source_map: dict[int, tuple[str, int]] | None
) -> int:
    if source_map and expanded_line in source_map:
        return source_map[expanded_line][1]
    return expanded_line


def _role_lookup(
    entry: XrefEntry, source_map: dict[int, tuple[str, int]] | None
) -> dict[int, str]:
    roles: dict[int, str] = {}
    for ref in entry.references:
        line = _mapped_line(ref.location.line, source_map)
        roles.setdefault(line, ref.role)
    return roles


def _collect_rename_edits(
    tagged: list[_TaggedToken],
    lines: list[str],
    entry: XrefEntry,
    new_name: str,
    source_map: dict[int, tuple[str, int]] | None,
) -> list[RenameEdit]:
    old_upper = entry.name.upper()
    roles_by_line = _role_lookup(entry, source_map)
    edits: list[RenameEdit] = []
    for idx, item in enumerate(tagged):
        tok = item.token
        if tok.value.upper() != old_upper:
            continue
        if _should_skip_token(tagged, idx):
            continue
        classification = _classify_token(tagged, idx, entry.kind)
        if classification is None:
            continue
        line_no = tok.location.line
        start_col = tok.location.column
        end_col = start_col + len(tok.value)
        if not (1 <= line_no <= len(lines)):
            continue
        raw_slice = lines[line_no - 1][start_col - 1 : end_col - 1]
        if raw_slice.upper() != old_upper:
            continue
        role = (
            "definition"
            if classification == "definition"
            else roles_by_line.get(line_no, "reference")
        )
        edits.append(
            RenameEdit(
                line=line_no,
                start_col=start_col,
                end_col=end_col,
                old_text=raw_slice,
                new_text=new_name,
                role=role,
            )
        )
    return edits


def _apply_line_edits(
    body: str, line_edits: list[RenameEdit], is_fixed: bool
) -> tuple[str | None, int]:
    """Apply all *line_edits* to *body*. Returns ``(new_body, overflow_width)``."""
    ordered = sorted(line_edits, key=lambda e: e.start_col, reverse=True)
    if not is_fixed:
        updated = body
        for edit in ordered:
            updated = (
                updated[: edit.start_col - 1]
                + edit.new_text
                + updated[edit.end_col - 1 :]
            )
        return updated, 0

    has_id_area = len(body) > TEXT_END_COL and bool(body[TEXT_END_COL:].strip())
    if has_id_area:
        code = body[TEXT_START_COL - 1 : TEXT_END_COL]
        for edit in ordered:
            rel_start = edit.start_col - TEXT_START_COL
            rel_end = edit.end_col - TEXT_START_COL
            code = code[:rel_start] + edit.new_text + code[rel_end:]
        trimmed = code.rstrip(" ")
        code_width = TEXT_END_COL - TEXT_START_COL + 1
        if len(trimmed) > code_width:
            return None, TEXT_START_COL - 1 + len(trimmed)
        return (
            body[: TEXT_START_COL - 1]
            + trimmed.ljust(code_width)
            + body[TEXT_END_COL:],
            0,
        )

    updated = body
    for edit in ordered:
        updated = (
            updated[: edit.start_col - 1] + edit.new_text + updated[edit.end_col - 1 :]
        )
    width = len(updated.rstrip(" "))
    if width > TEXT_END_COL:
        return None, width
    return updated, 0


def _check_overflow(
    lines: list[str],
    fixed_lines: list[bool],
    edits: list[RenameEdit],
    old_name: str,
    new_name: str,
) -> list[str]:
    by_line: dict[int, list[RenameEdit]] = {}
    for edit in edits:
        by_line.setdefault(edit.line, []).append(edit)
    errors: list[str] = []
    for line_no in sorted(by_line):
        new_body, overflow_width = _apply_line_edits(
            lines[line_no - 1], by_line[line_no], fixed_lines[line_no - 1]
        )
        if new_body is None:
            errors.append(
                f"renaming '{old_name}' to '{new_name}' on line {line_no} "
                f"would overflow fixed-format column {TEXT_END_COL} "
                f"(width {overflow_width})"
            )
    return errors


def _format_flags(
    source: str, lines: list[str], fixed_format: bool | None
) -> tuple[bool, list[bool]]:
    is_fixed = (
        bool(fixed_format)
        if fixed_format is not None
        else detect_fixed_format(strip_compiler_directives(source))
    )
    free_flags = free_format_flags(lines) if is_fixed else [True] * len(lines)
    fixed_lines = [is_fixed and not free_flags[i] for i in range(len(lines))]
    return is_fixed, fixed_lines


def plan_rename(
    source: str,
    ast: CobolProgram,
    old_name: str,
    new_name: str,
    *,
    kind: str = "auto",
    source_map: dict[int, tuple[str, int]] | None = None,
    source_file: str | None = None,
    fixed_format: bool | None = None,
) -> RenamePlan:
    """Plan a safe AST+XREF+lexer rename of *old_name* to *new_name* in *source*."""
    lines = split_source_lines(source)
    is_fixed, fixed_lines = _format_flags(source, lines, fixed_format)
    xref = XrefAnalyzer().analyze(ast)
    caveats = list(dict.fromkeys(xref.caveats))
    if ast.contained_programs:
        caveats.append(
            "source file contains multiple program units; rename covers the selected unit only"
        )
    plan = RenamePlan(
        old_name=old_name.strip(),
        new_name=new_name.strip(),
        caveats=caveats,
        fixed_format=is_fixed,
    )

    name_error = _validate_new_name(old_name, new_name)
    if name_error is not None:
        plan.errors.append(name_error)
        return plan

    entry, target_error = _resolve_target_entry(xref, old_name, kind)
    if entry is None:
        plan.errors.append(target_error or f"symbol '{old_name}' could not be resolved")
        return plan
    plan.kind = entry.kind

    collision = _check_collision(xref, entry, new_name)
    if collision is not None:
        plan.errors.append(collision)
        return plan

    copybook_error = _check_copybook_origin(entry, source_map, source_file)
    if copybook_error is not None:
        plan.errors.append(copybook_error)
        return plan

    tagged = _tag_tokens(_lex_with_format(lines, fixed_lines))
    edits = _collect_rename_edits(tagged, lines, entry, plan.new_name, source_map)
    if not any(e.role == "definition" for e in edits):
        def_line = (
            _mapped_line(entry.definition.line, source_map)
            if entry.definition is not None
            else None
        )
        plan.errors.append(
            f"could not locate declaration token for '{entry.name}'"
            + (f" at line {def_line}" if def_line is not None else "")
        )
        return plan

    overflow_errors = _check_overflow(
        lines, fixed_lines, edits, plan.old_name, plan.new_name
    )
    if overflow_errors:
        plan.errors.extend(overflow_errors)
        return plan

    plan.edits = edits
    return plan


def apply_rename(source: str, plan: RenamePlan) -> str:
    """Apply a validated :class:`RenamePlan` to *source* and return the result.

    Raises ``ValueError`` if ``plan.errors`` is non-empty or if applying any
    line edit would overflow fixed-format column 72.
    """
    if plan.errors:
        raise ValueError("; ".join(plan.errors))
    if not plan.edits:
        return source
    raw_lines = split_source_lines(source, keepends=True)
    lines = [raw.rstrip("\r\n") for raw in raw_lines]
    _is_fixed, fixed_lines = _format_flags(source, lines, plan.fixed_format)

    by_line: dict[int, list[RenameEdit]] = {}
    for edit in plan.edits:
        if not (1 <= edit.line <= len(raw_lines)):
            raise ValueError(f"rename edit line {edit.line} out of range")
        by_line.setdefault(edit.line, []).append(edit)

    out_lines: list[str] = []
    for line_no, raw in enumerate(raw_lines, start=1):
        line_edits = by_line.get(line_no)
        if not line_edits:
            out_lines.append(raw)
            continue
        body = lines[line_no - 1]
        ending = raw[len(body) :]
        new_body, overflow_width = _apply_line_edits(
            body, line_edits, fixed_lines[line_no - 1]
        )
        if new_body is None:
            raise ValueError(
                f"renaming line {line_no} would overflow fixed-format column "
                f"{TEXT_END_COL} (width {overflow_width})"
            )
        out_lines.append(new_body + ending)
    return "".join(out_lines)


__all__ = [
    "RENAME_KINDS",
    "RenameEdit",
    "RenamePlan",
    "apply_rename",
    "plan_rename",
]
