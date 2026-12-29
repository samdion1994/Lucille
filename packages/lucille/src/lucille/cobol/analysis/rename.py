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
from ..models.data_items import CobolDataItem, ConditionNameItem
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
    {"PERFORM", "GO", "GOTO", "PROCEED", "ALTER"}
)
_FILE_OP_WORDS: frozenset[str] = frozenset(
    {"OPEN", "CLOSE", "READ", "START", "DELETE", "RETURN", "SORT", "MERGE", "UNLOCK"}
)
_OPEN_MODE_WORDS: frozenset[str] = frozenset({"INPUT", "OUTPUT", "I-O", "EXTEND"})
_OPEN_CLAUSE_WORDS: frozenset[str] = frozenset({"REVERSED", "WITH", "NO", "REWIND"})
_FILE_CLOSE_CLAUSE_WORDS: frozenset[str] = frozenset(
    {"REEL", "UNIT", "FOR", "REMOVAL", "WITH", "NO", "REWIND", "LOCK", "REVERSED"}
)
_NON_SORT_STMT_VERBS: frozenset[str] = frozenset(
    {
        "ACCEPT",
        "ADD",
        "ALLOCATE",
        "ALTER",
        "CALL",
        "CANCEL",
        "CLOSE",
        "COMPUTE",
        "CONTINUE",
        "DELETE",
        "DISPLAY",
        "DIVIDE",
        "DIVISION",
        "ELSE",
        "END-ADD",
        "END-CALL",
        "END-COMPUTE",
        "END-DELETE",
        "END-DIVIDE",
        "END-EVALUATE",
        "END-IF",
        "END-INVOKE",
        "END-JSON",
        "END-MULTIPLY",
        "END-PERFORM",
        "END-READ",
        "END-RETURN",
        "END-REWRITE",
        "END-SEARCH",
        "END-START",
        "END-STRING",
        "END-SUBTRACT",
        "END-UNSTRING",
        "END-WRITE",
        "END-XML",
        "ENTRY",
        "EVALUATE",
        "EXEC",
        "EXIT",
        "FREE",
        "GO",
        "GOBACK",
        "GOTO",
        "IF",
        "INITIALIZE",
        "INSPECT",
        "INVOKE",
        "JSON",
        "MOVE",
        "MULTIPLY",
        "NEXT",
        "OPEN",
        "PERFORM",
        "RAISE",
        "READ",
        "RELEASE",
        "RESUME",
        "RETURN",
        "REWRITE",
        "SEARCH",
        "SET",
        "START",
        "STOP",
        "STRING",
        "SUBTRACT",
        "UNLOCK",
        "UNSTRING",
        "WHEN",
        "WRITE",
        "XML",
    }
)
_END_UNIT_KINDS: frozenset[str] = frozenset({"PROGRAM", "CLASS", "METHOD", "FUNCTION"})
_REPLACE_STARTERS: frozenset[str] = frozenset(
    {"=", "ALSO", "OFF", "LEADING", "TRAILING"}
)
_IO_CONTROL_STOP_WORDS: frozenset[str] = frozenset(
    {
        "APPLY",
        "AREA",
        "CONTAINS",
        "FILE",
        "FOR",
        "I-O-CONTROL",
        "MULTIPLE",
        "OF",
        "ON",
        "POSITION",
        "RECORD",
        "RERUN",
        "SAME",
        "SORT",
        "SORT-MERGE",
        "TAPE",
        "WRITE-ONLY",
    }
)
_EXEC_CICS_VALUE_OPTIONS: frozenset[str] = frozenset(
    {
        "ABSTIME",
        "ADDRESS",
        "AREA",
        "BROWSETOKEN",
        "CCSID",
        "COMMAREA",
        "COMMONWORKAREA",
        "COMPAREMAX",
        "COMPAREMIN",
        "CURSOR",
        "CVDA",
        "CWA",
        "DATA",
        "DATALENGTH",
        "DATATYPE",
        "DATE",
        "DATEFORM",
        "DATESEP",
        "DAYCOUNT",
        "DAYOFMONTH",
        "DAYOFWEEK",
        "DDMMYY",
        "ECADDR",
        "EIB",
        "ENABLESTATUS",
        "FILL",
        "FLENGTH",
        "FROM",
        "FROMLENGTH",
        "GROUPID",
        "HOSTLENGTH",
        "HOURS",
        "INCREMENT",
        "INITIMG",
        "INPUTMSG",
        "INPUTMSGLEN",
        "INTERVAL",
        "INTO",
        "ITEM",
        "KEYLENGTH",
        "LENGTH",
        "MAXFLENGTH",
        "MAXIMUM",
        "MAXLENGTH",
        "MEDIATYPE",
        "MESSAGE",
        "MILLISECONDS",
        "MINIMUM",
        "MINUTES",
        "MMDDYY",
        "MONTHOFYEAR",
        "MSG",
        "MSGLEN",
        "NETNAME",
        "NEWPASSWORD",
        "NEXT",
        "NUMITEMS",
        "NUMLINES",
        "NUMREC",
        "NUMTAB",
        "OPENSTATUS",
        "PASSWORD",
        "PATHLENGTH",
        "PTR",
        "QUERYSTRLEN",
        "RBA",
        "READINTEG",
        "REASON",
        "REQID",
        "RESP",
        "RESP2",
        "RETCODE",
        "RIDFLD",
        "RRN",
        "SECONDS",
        "SET",
        "SOURCELENGTH",
        "STATE",
        "STATUS",
        "STATUSCODE",
        "STATUSLEN",
        "STATUSTEXT",
        "SUBCODE1",
        "SUBCODE2",
        "TARGETLENGTH",
        "TASK",
        "TCTUA",
        "TERMID",
        "TEXT",
        "TEXTLEN",
        "TIME",
        "TIMESEP",
        "TOKEN",
        "TOLENGTH",
        "TWA",
        "USERID",
        "VALUE",
        "XRBA",
        "YEAR",
        "YYDDD",
        "YYDDMM",
        "YYMMDD",
    }
)
_EXEC_DLI_VALUE_OPTIONS: frozenset[str] = frozenset(
    {
        "AREA",
        "COUNT",
        "DATA",
        "DATALENGTH",
        "FEEDBACKLEN",
        "FIELDLENGTH",
        "FROM",
        "ID",
        "INTO",
        "KEYFEEDBACK",
        "LENGTH",
        "LOCKCLASS",
        "MAXLENGTH",
        "OFFSET",
        "OPTIONS",
        "PCB",
        "RESP",
        "RESP2",
        "SEGLENGTH",
        "SET",
        "SIZE",
        "STAT",
        "TOKEN",
        "VALUE",
    }
)
_DLI_RELATIONAL_OPS: frozenset[str] = frozenset(
    {"=", "<>", "!=", "<", ">", "<=", ">=", "EQ", "NE", "LT", "GT", "LE", "GE"}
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
    in_copy_or_replace: bool = False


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


def _starts_copy_or_replace(tokens: list[Token], idx: int) -> bool:
    tok = tokens[idx]
    if tok.type == TokenType.COPY:
        return True
    if tok.value.upper() == "REPLACE" and idx + 1 < len(tokens):
        return tokens[idx + 1].value.upper() in _REPLACE_STARTERS
    return False


def _update_exec_state(
    tok: Token, in_exec: bool, exec_kind: str | None, paren_depth: int
) -> tuple[bool, str | None, int]:
    if tok.type == TokenType.EXEC:
        return True, None, 0
    if tok.type == TokenType.END_EXEC:
        return False, None, 0
    if not in_exec:
        return False, None, 0
    if exec_kind is None:
        return True, tok.value.upper(), 0
    if tok.type == TokenType.LEFT_PAREN:
        return True, exec_kind, paren_depth + 1
    if tok.type == TokenType.RIGHT_PAREN:
        return True, exec_kind, max(0, paren_depth - 1)
    return True, exec_kind, paren_depth


def _tag_tokens(tokens: list[Token]) -> list[_TaggedToken]:
    division = "IDENTIFICATION"
    in_exec = False
    exec_kind: str | None = None
    paren_depth = 0
    in_copy = False
    in_pseudo = False
    prev_eq = False
    tagged: list[_TaggedToken] = []
    for idx, tok in enumerate(tokens):
        if not in_exec and not in_copy and _starts_copy_or_replace(tokens, idx):
            in_copy = True
            in_pseudo = False
            prev_eq = False
        if in_copy:
            if tok.type == TokenType.ASSIGN:
                in_pseudo = not in_pseudo if prev_eq else in_pseudo
                prev_eq = not prev_eq
            else:
                prev_eq = False
            tagged.append(_TaggedToken(tok, division, False, None, 0, True))
            if tok.type == TokenType.PERIOD and not in_pseudo:
                in_copy = False
            continue
        if tok.type in _DIVISION_TOKEN_MAP:
            division = _DIVISION_TOKEN_MAP[tok.type]
        elif tok.type == TokenType.PROGRAM_ID:
            division = "IDENTIFICATION"
        in_exec, exec_kind, paren_depth = _update_exec_state(
            tok, in_exec, exec_kind, paren_depth
        )
        tagged.append(_TaggedToken(tok, division, in_exec, exec_kind, paren_depth))
    return tagged


def _should_skip_token(tagged: list[_TaggedToken], idx: int) -> bool:
    item = tagged[idx]
    tok = item.token
    if item.in_copy_or_replace:
        return True
    if tok.type == TokenType.STRING_LITERAL or item.division == "IDENTIFICATION":
        return True
    prev_tok = tagged[idx - 1].token if idx > 0 else None
    if prev_tok is None:
        return False
    prev_up = prev_tok.value.upper()
    if prev_up == "ASSIGN":
        return True
    if prev_up == "TO" and idx >= 2 and tagged[idx - 2].token.value.upper() == "ASSIGN":
        return True
    return (
        prev_up in _END_UNIT_KINDS
        and idx >= 2
        and tagged[idx - 2].token.value.upper() == "END"
    )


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


def _exec_block_start(tagged: list[_TaggedToken], idx: int) -> int | None:
    probe = idx
    while probe >= 0 and tagged[probe].in_exec:
        if tagged[probe].token.type == TokenType.EXEC:
            return probe
        probe -= 1
    return None


def _exec_enclosing_option(tagged: list[_TaggedToken], idx: int) -> str | None:
    """Return the upper-cased EXEC option keyword owning the depth-1 ``(...)``."""
    probe = idx - 1
    while probe >= 0 and tagged[probe].in_exec:
        if (
            tagged[probe].token.type == TokenType.LEFT_PAREN
            and tagged[probe].exec_paren_depth == 1
        ):
            if probe >= 1 and tagged[probe - 1].in_exec:
                return tagged[probe - 1].token.value.upper()
            return None
        probe -= 1
    return None


def _is_exec_cics_handle_paragraph(tagged: list[_TaggedToken], idx: int) -> bool:
    """True when *idx* is a paragraph/section label in ``EXEC CICS HANDLE ...``."""
    item = tagged[idx]
    if (
        item.exec_kind != "CICS"
        or item.exec_paren_depth != 1
        or _in_cics_translator_func(tagged, idx)
    ):
        return False
    start = _exec_block_start(tagged, idx)
    if start is None or start + 3 >= len(tagged):
        return False
    if tagged[start + 2].token.value.upper() != "HANDLE":
        return False
    handle_kind = tagged[start + 3].token.value.upper()
    option = _exec_enclosing_option(tagged, idx)
    if option is None:
        return False
    if handle_kind == "ABEND":
        return option == "LABEL"
    if handle_kind in ("CONDITION", "AID"):
        return option not in ("RESP", "RESP2")
    return False


def _is_procedure_thru(tagged: list[_TaggedToken], thru_idx: int) -> bool:
    """True when ``THRU``/``THROUGH`` at *thru_idx* continues a procedure range."""
    before = thru_idx - 1
    if before < 0 or tagged[before].division != "PROCEDURE":
        return False
    return _is_procedure_reference(
        tagged, before, KIND_PARAGRAPH
    ) or _is_procedure_reference(tagged, before, KIND_SECTION)


def _is_procedure_reference(
    tagged: list[_TaggedToken],
    idx: int,
    kind: str,
    *,
    include_debugging: bool = True,
) -> bool:
    if tagged[idx].division != "PROCEDURE":
        return False
    if tagged[idx].in_exec:
        return _is_exec_cics_handle_paragraph(tagged, idx)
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
    if _matches_procedure_context(tagged, idx, kind, prev_up):
        return True
    if include_debugging and _in_use_for_debugging_list(tagged, idx):
        return True
    return _in_goto_target_list(tagged, idx)


def _matches_procedure_context(
    tagged: list[_TaggedToken], idx: int, kind: str, prev_up: str
) -> bool:
    if prev_up in ("THRU", "THROUGH"):
        return _is_procedure_thru(tagged, idx - 1)
    if prev_up == "TO":
        return _preceded_by_goto_or_proceed(tagged, idx - 1)
    if prev_up in ("PROCEDURE", "IS"):
        return _preceded_by_sort_procedure(tagged, idx - 1)
    if kind == KIND_SECTION and prev_up in ("OF", "IN"):
        return _is_qualified_procedure_target(tagged, idx - 1)
    return False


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


_GOTO_LIST_STOP_WORDS: frozenset[str] = (
    frozenset({"DEPENDING", "ON", "TO", "GO", "GOTO", "PROCEED"}) | _NON_SORT_STMT_VERBS
)


def _is_goto_list_step(tok: Token) -> bool:
    if tok.type in (TokenType.COMMA, TokenType.SEMICOLON):
        return True
    word = tok.value.upper()
    if word in ("OF", "IN"):
        return True
    return tok.type == TokenType.IDENTIFIER and word not in _GOTO_LIST_STOP_WORDS


def _in_goto_target_list(tagged: list[_TaggedToken], idx: int) -> bool:
    """True when *idx* is a later paragraph in ``GO TO P1[, P2] [OF SEC] ...``."""
    if idx <= 0 or tagged[idx - 1].token.value.upper() in ("OF", "IN"):
        return False
    probe = idx - 1
    while probe >= 0 and _is_goto_list_step(tagged[probe].token):
        probe -= 1
    if probe < 0:
        return False
    head = tagged[probe].token.value.upper()
    if head in ("GO", "GOTO"):
        return True
    return head == "TO" and _preceded_by_goto_or_proceed(tagged, probe)


_DEBUGGING_LIST_WORDS: frozenset[str] = frozenset({"OF", "IN", "ALL", "REFERENCES"})


def _in_use_for_debugging_list(tagged: list[_TaggedToken], idx: int) -> bool:
    """True when *idx* is a procedure target in ``USE FOR DEBUGGING ON ...``."""
    if idx <= 0:
        return False
    prev_up = tagged[idx - 1].token.value.upper()
    if prev_up in ("OF", "IN"):
        return False
    probe = idx - 1
    while probe >= 0 and tagged[probe].division == "PROCEDURE":
        tok = tagged[probe].token
        word = tok.value.upper()
        if word == "ON":
            return probe >= 1 and tagged[probe - 1].token.value.upper() == "DEBUGGING"
        if tok.type in (TokenType.COMMA, TokenType.SEMICOLON) or (
            word in _DEBUGGING_LIST_WORDS
        ):
            probe -= 1
            continue
        if tok.type == TokenType.IDENTIFIER and word not in _NON_SORT_STMT_VERBS:
            probe -= 1
            continue
        return False
    return False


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


def _is_in_io_control_section(tagged: list[_TaggedToken], idx: int) -> bool:
    probe = idx - 1
    while probe >= 0 and tagged[probe].division == "ENVIRONMENT":
        word = tagged[probe].token.value.upper()
        if word == "I-O-CONTROL":
            return True
        if word == "FILE-CONTROL":
            return False
        probe -= 1
    return False


def _io_control_sentence_words(tagged: list[_TaggedToken], idx: int) -> set[str]:
    words: set[str] = set()
    probe = idx - 1
    while probe >= 0 and tagged[probe].division == "ENVIRONMENT":
        tok = tagged[probe].token
        word = tok.value.upper()
        if tok.type == TokenType.PERIOD or word == "I-O-CONTROL":
            break
        words.add(word)
        probe -= 1
    return words


def _in_io_control_file_ref(tagged: list[_TaggedToken], idx: int) -> bool:
    """True when *idx* names a file in ``I-O-CONTROL`` clauses."""
    if tagged[idx].division != "ENVIRONMENT" or not _is_in_io_control_section(
        tagged, idx
    ):
        return False
    sentence_words = _io_control_sentence_words(tagged, idx)
    prev_up = tagged[idx - 1].token.value.upper()
    if "RERUN" in sentence_words and prev_up == "OF":
        return True
    probe = idx - 1
    while probe >= 0 and tagged[probe].division == "ENVIRONMENT":
        tok = tagged[probe].token
        word = tok.value.upper()
        if tok.type == TokenType.PERIOD or word in _IO_CONTROL_STOP_WORDS:
            break
        if tok.type in (TokenType.IDENTIFIER, TokenType.COMMA):
            probe -= 1
            continue
        break
    head = tagged[probe].token.value.upper() if probe >= 0 else ""
    if "SAME" in sentence_words and head in ("FOR", "AREA"):
        return True
    if "APPLY" in sentence_words and head in ("ON", "WRITE-ONLY"):
        return True
    if "MULTIPLE" in sentence_words:
        if head in ("CONTAINS", "FILE", "TAPE"):
            return True
        if idx >= 2 and tagged[idx - 2].token.value.upper() == "POSITION":
            return True
    return False


def _is_file_reference(tagged: list[_TaggedToken], idx: int) -> bool:
    prev_tok = tagged[idx - 1].token if idx > 0 else None
    if prev_tok is None or tagged[idx].in_exec:
        return False
    if tagged[idx].division == "ENVIRONMENT":
        return _in_io_control_file_ref(tagged, idx)
    prev_up = prev_tok.value.upper()
    if prev_up in _FILE_OP_WORDS or prev_up in _OPEN_MODE_WORDS:
        return _in_file_statement_head(tagged, idx)
    if _in_sort_merge_file_list(tagged, idx):
        return True
    if prev_up == "ON":
        return idx >= 2 and tagged[idx - 2].token.value.upper() in (
            "EXCEPTION",
            "ERROR",
            "STANDARD",
            "PROCEDURE",
        )
    return _in_open_or_close_file_list(tagged, idx)


def _is_open_head_step(tok: Token) -> bool:
    if tok.type in (TokenType.COMMA, TokenType.SEMICOLON):
        return True
    word = tok.value.upper()
    if word in _OPEN_MODE_WORDS or word in _OPEN_CLAUSE_WORDS:
        return True
    return tok.type == TokenType.IDENTIFIER and word not in _NON_SORT_STMT_VERBS


def _in_file_statement_head(tagged: list[_TaggedToken], idx: int) -> bool:
    if tagged[idx].division != "PROCEDURE":
        return False
    prev_up = tagged[idx - 1].token.value.upper()
    if prev_up in _FILE_OP_WORDS:
        return True
    probe = idx - 1
    while probe >= 0 and tagged[probe].division == "PROCEDURE":
        tok = tagged[probe].token
        if tok.value.upper() == "OPEN":
            return True
        if _is_open_head_step(tok):
            probe -= 1
            continue
        return False
    return False


def _is_open_close_list_step(tok: Token) -> bool:
    if tok.type in (TokenType.COMMA, TokenType.SEMICOLON):
        return True
    word = tok.value.upper()
    if word in _OPEN_MODE_WORDS or word in _FILE_CLOSE_CLAUSE_WORDS:
        return True
    return tok.type == TokenType.IDENTIFIER and word not in _NON_SORT_STMT_VERBS


def _in_open_or_close_file_list(tagged: list[_TaggedToken], idx: int) -> bool:
    if tagged[idx].division != "PROCEDURE":
        return False
    probe = idx - 1
    while probe >= 0 and tagged[probe].division == "PROCEDURE":
        tok = tagged[probe].token
        if tok.value.upper() in ("OPEN", "CLOSE", "UNLOCK"):
            return True
        if _is_open_close_list_step(tok):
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
        if word in _NON_SORT_STMT_VERBS:
            return False
        probe -= 1
    return False


def _in_sort_merge_file_list(tagged: list[_TaggedToken], idx: int) -> bool:
    """True when *idx* is any file in ``SORT``/``MERGE`` ``USING``/``GIVING``."""
    if tagged[idx].division != "PROCEDURE":
        return False
    probe = idx - 1
    while probe >= 0 and tagged[probe].division == "PROCEDURE":
        tok = tagged[probe].token
        word = tok.value.upper()
        if word in ("USING", "GIVING"):
            return _in_sort_or_merge_file_clause(tagged, probe)
        if tok.type in (TokenType.IDENTIFIER, TokenType.COMMA) and (
            word not in _NON_SORT_STMT_VERBS
        ):
            probe -= 1
            continue
        return False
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
    if item.exec_kind not in _EXEC_PAREN_KINDS or item.exec_paren_depth <= 0:
        return False
    if _in_cics_translator_func(tagged, idx):
        return False
    option = _exec_enclosing_option(tagged, idx)
    if option is None:
        return False
    if item.exec_kind == "CICS":
        return option in _EXEC_CICS_VALUE_OPTIONS
    if option in _EXEC_DLI_VALUE_OPTIONS:
        return True
    return (
        option == "WHERE"
        and idx >= 1
        and tagged[idx - 1].token.value.upper() in _DLI_RELATIONAL_OPS
    )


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
    if _is_procedure_reference(
        tagged, idx, KIND_PARAGRAPH, include_debugging=False
    ) or _is_procedure_reference(tagged, idx, KIND_SECTION, include_debugging=False):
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


def _root_program(ast: CobolProgram) -> CobolProgram:
    root = ast
    while isinstance(getattr(root, "parent", None), CobolProgram):
        root = root.parent  # type: ignore[assignment]
    return root


def _unit_start_line(
    unit: CobolProgram, source_map: dict[int, tuple[str, int]] | None
) -> int:
    if getattr(unit, "location", None) is not None:
        return _mapped_line(unit.location.line, source_map)
    div_lines = [
        _mapped_line(div.location.line, source_map)
        for div in unit.divisions
        if getattr(div, "location", None) is not None
    ]
    return min(div_lines) if div_lines else 1


def _unit_line_span(
    ast: CobolProgram,
    total_lines: int,
    source_map: dict[int, tuple[str, int]] | None,
) -> tuple[int, int] | None:
    """Return ``(start_line, end_line)`` for *ast* in multi-unit files, else ``None``."""
    all_units = _root_program(ast).program_units()
    if len(all_units) <= 1:
        return None
    own_start = _unit_start_line(ast, source_map)
    later = [
        start
        for unit in all_units
        if unit is not ast and (start := _unit_start_line(unit, source_map)) > own_start
    ]
    own_end = (min(later) - 1) if later else total_lines
    return own_start, own_end


def _item_is_global(item: CobolDataItem) -> bool:
    node: Any = item
    while isinstance(node, CobolDataItem):
        if getattr(node, "is_global", False):
            return True
        fd_clauses = node.get_metadata("fd_clauses")
        if isinstance(fd_clauses, dict) and fd_clauses.get("global"):
            return True
        node = getattr(node, "parent", None)
    return False


def _is_global_symbol(ast: CobolProgram, entry: XrefEntry) -> bool:
    """True when *entry* is declared ``IS GLOBAL`` (or under a GLOBAL record/FD)."""
    if ast.data_division is None:
        return False
    target = entry.name.upper()
    if entry.kind == KIND_FILE:
        for item in ast.get_data_items():
            fd_clauses = item.get_metadata("fd_clauses")
            fd_file = (item.get_metadata("fd_file_name") or "").upper()
            if (
                isinstance(fd_clauses, dict)
                and fd_clauses.get("global")
                and fd_file == target
            ):
                return True
        return False
    if entry.kind in (KIND_DATA_ITEM, KIND_CONDITION_NAME):
        for item in ast.get_data_items():
            if not _item_is_global(item):
                continue
            if (item.name or "").upper() == target:
                return True
            if any(
                isinstance(child, ConditionNameItem)
                and (child.name or "").upper() == target
                for child in item.children
            ):
                return True
    return False


def _check_multi_unit_safety(
    ast: CobolProgram,
    entry: XrefEntry,
    unit_span: tuple[int, int] | None,
    source_map: dict[int, tuple[str, int]] | None,
) -> str | None:
    """Refuse renaming ``IS GLOBAL`` symbols or symbols shared across program units."""
    if _is_global_symbol(ast, entry):
        return (
            f"symbol '{entry.name}' is declared IS GLOBAL; refusing single-unit rename"
        )
    if unit_span is None:
        return None
    start_line, end_line = unit_span
    if entry.definition is not None:
        def_line = _mapped_line(entry.definition.line, source_map)
        if not (start_line <= def_line <= end_line):
            return (
                f"symbol '{entry.name}' is declared outside program unit "
                f"'{ast.program_name}' (line {def_line}); refusing single-unit rename"
            )
    for ref in entry.references:
        ref_line = _mapped_line(ref.location.line, source_map)
        if not (start_line <= ref_line <= end_line):
            return (
                f"symbol '{entry.name}' is referenced across multiple program units "
                f"(line {ref_line}); refusing single-unit rename"
            )
    if (
        getattr(ast, "unit_kind", "PROGRAM") in ("FACTORY", "OBJECT")
        and entry.kind in (KIND_DATA_ITEM, KIND_CONDITION_NAME)
        and any(u.enclosing_program is ast for u in _root_program(ast).program_units())
    ):
        return (
            f"symbol '{entry.name}' in {ast.unit_kind} is shared with contained "
            "methods; refusing single-unit rename"
        )
    return None


def _collect_rename_edits(
    tagged: list[_TaggedToken],
    lines: list[str],
    entry: XrefEntry,
    new_name: str,
    source_map: dict[int, tuple[str, int]] | None,
    unit_span: tuple[int, int] | None = None,
) -> list[RenameEdit]:
    old_upper = entry.name.upper()
    roles_by_line = _role_lookup(entry, source_map)
    edits: list[RenameEdit] = []
    for idx, item in enumerate(tagged):
        tok = item.token
        line_no = tok.location.line
        if unit_span is not None and not (unit_span[0] <= line_no <= unit_span[1]):
            continue
        if tok.value.upper() != old_upper:
            continue
        if _should_skip_token(tagged, idx):
            continue
        classification = _classify_token(tagged, idx, entry.kind)
        if classification is None:
            continue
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
    free_flags = free_format_flags(lines, initial_free=not is_fixed)
    fixed_lines = [not flag for flag in free_flags]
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
    unit_span = _unit_line_span(ast, len(lines), source_map)
    if unit_span is not None:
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

    multi_unit_error = _check_multi_unit_safety(ast, entry, unit_span, source_map)
    if multi_unit_error is not None:
        plan.errors.append(multi_unit_error)
        return plan

    tagged = _tag_tokens(_lex_with_format(lines, fixed_lines))
    edits = _collect_rename_edits(
        tagged, lines, entry, plan.new_name, source_map, unit_span
    )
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
