"""Deterministic, semantics-preserving autofixes for selected lint findings.

Every fix in this module is span-based and conservative:

* Fixed-format sequence areas (columns 1-6) and identification areas
  (columns 73-80) are preserved verbatim.
* Findings originating inside an expanded copybook are never edited and are
  recorded explicitly in :attr:`FixSummary.skipped`.
* Any finding whose edit cannot be proven safe (for example, non-blank text
  past column 72, a multi-target or non-standalone ``MOVE``, an ambiguous
  multi-statement ``STOP RUN`` line, or an ``EVALUATE`` without
  ``END-EVALUATE`` or without room before column 72) is skipped with a
  concrete reason.
* ``next-sentence`` is intentionally excluded from :data:`FIXABLE_RULES` and
  always recorded as skipped because replacing ``NEXT SENTENCE`` with
  ``CONTINUE`` changes runtime control flow whenever statements follow
  ``END-IF`` before the next period.

Supported rules (:data:`FIXABLE_RULES`):

* ``line-length`` -- trim trailing blanks beyond column 72 (and trailing
  blanks past column 80 when an identification stamp occupies columns 73-80)
  for ``line-length`` findings present in the lint report.
* ``stop-run-in-subprogram`` -- replace ``STOP RUN`` (without
  ``RETURNING``/``GIVING``) with ``GOBACK``.
* ``evaluate-other`` -- insert ``WHEN OTHER CONTINUE`` before the matching
  ``END-EVALUATE`` when fixed-format column width permits.
* ``self-assignment`` -- comment out a standalone single-target
  ``MOVE X TO X [.]`` line when doing so cannot drop a sentence-ending period
  or leave an empty conditional block.
"""

from __future__ import annotations

from collections.abc import Iterable, Sequence
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from lucille.core.lines import split_source_lines

from .._source_directive import free_format_flags
from .._source_text.columns import (
    ALL_COMMENT_INDICATORS,
    AREA_B_COL,
    IDENTIFICATION_END_COL,
    INDICATOR_COL,
    TEXT_END_COL,
    TEXT_START_COL,
    indicator,
    is_fixed_continuation_line,
)
from .._source_text.source_format import detect_fixed_format
from ..lexer import CobolLexer, Token, TokenType
from ..models.program import CobolProgram
from ..models.statements.base import CobolStatement, iter_clause_bodies, walk_statements
from ..models.statements.control import EvaluateStatement, StopStatement
from ..models.statements.data import MoveStatement
from ..models.walk import all_paragraphs
from ..preprocess import strip_compiler_directives
from .caveats import input_caveats
from .lint import LintFinding, LintReport

#: Lint rules that have a deterministic, semantics-preserving autofix.
FIXABLE_RULES: tuple[str, ...] = (
    "line-length",
    "stop-run-in-subprogram",
    "evaluate-other",
    "self-assignment",
)

_FIXABLE_SET: frozenset[str] = frozenset(FIXABLE_RULES)

#: Tokens ignored when inspecting syntactic code structure on a line.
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

_BlockKey = tuple[int, str, int | None]


@dataclass(frozen=True)
class SourceEdit:
    """One span-based replacement in a COBOL source file (1-based coordinates).

    ``start_col`` is 1-based inclusive and ``end_col`` is 1-based exclusive.
    A pure insertion before ``(start_line, start_col)`` has
    ``start_line == end_line`` and ``start_col == end_col``.
    """

    start_line: int
    start_col: int
    end_line: int
    end_col: int
    replacement: str
    rule: str
    description: str

    def to_dict(self) -> dict[str, Any]:
        return {
            "start_line": self.start_line,
            "start_col": self.start_col,
            "end_line": self.end_line,
            "end_col": self.end_col,
            "replacement": self.replacement,
            "rule": self.rule,
            "description": self.description,
        }


@dataclass(frozen=True)
class SkippedFinding:
    """A lint finding that was intentionally not autofixed, with the reason."""

    rule: str
    line: int | None
    reason: str
    symbol: str | None = None

    def to_dict(self) -> dict[str, Any]:
        return {
            "rule": self.rule,
            "line": self.line,
            "symbol": self.symbol,
            "reason": self.reason,
        }


@dataclass
class FixSummary:
    """Outcome of :func:`fix_lint_report`."""

    edits: list[SourceEdit] = field(default_factory=list)
    skipped: list[SkippedFinding] = field(default_factory=list)
    caveats: list[str] = field(default_factory=list)
    fixed_by_rule: dict[str, int] = field(default_factory=dict)

    @property
    def applied_count(self) -> int:
        return len(self.edits)

    @property
    def skipped_count(self) -> int:
        return len(self.skipped)

    @property
    def changed(self) -> bool:
        return bool(self.edits)

    def to_dict(self) -> dict[str, Any]:
        return {
            "applied_count": self.applied_count,
            "skipped_count": self.skipped_count,
            "changed": self.changed,
            "fixed_by_rule": dict(self.fixed_by_rule),
            "edits": [edit.to_dict() for edit in self.edits],
            "skipped": [item.to_dict() for item in self.skipped],
            "caveats": list(self.caveats),
        }


@dataclass(frozen=True)
class _SourceLayout:
    """Line slices, line-ending style, fixed/free flags, and lexed tokens."""

    source: str
    lines: list[str]
    raw_lines: list[str]
    line_starts: list[int]
    line_ending: str
    fixed_lines: list[bool]
    tokens: list[Token]
    tokens_by_line: dict[int, list[Token]]


def _build_line_starts(raw_lines: list[str]) -> list[int]:
    starts: list[int] = []
    offset = 0
    for raw in raw_lines:
        starts.append(offset)
        offset += len(raw)
    return starts


def _detect_line_ending(raw_lines: list[str]) -> str:
    for raw in raw_lines:
        if raw.endswith("\r\n"):
            return "\r\n"
        if raw.endswith("\r"):
            return "\r"
        if raw.endswith("\n"):
            return "\n"
    return "\n"


def _edit_offsets(
    edit: SourceEdit,
    raw_lines: list[str],
    line_starts: list[int],
) -> tuple[int, int]:
    """Convert *edit*'s 1-based line/column span to ``(start, end)`` char offsets."""
    count = len(raw_lines)
    if not (1 <= edit.start_line <= count and 1 <= edit.end_line <= count):
        raise ValueError(
            f"edit line out of range ({edit.start_line}-{edit.end_line} vs {count})"
        )
    if edit.start_col < 1 or edit.end_col < 1:
        raise ValueError(f"edit column must be >= 1 ({edit.start_col}, {edit.end_col})")
    start_raw = raw_lines[edit.start_line - 1]
    end_raw = raw_lines[edit.end_line - 1]
    start_body_len = len(start_raw.rstrip("\r\n"))
    end_body_len = len(end_raw.rstrip("\r\n"))
    if edit.start_col - 1 > start_body_len or edit.end_col - 1 > end_body_len:
        raise ValueError(
            f"edit column out of range on line {edit.start_line}-{edit.end_line}"
        )
    start_off = line_starts[edit.start_line - 1] + (edit.start_col - 1)
    end_off = line_starts[edit.end_line - 1] + (edit.end_col - 1)
    if start_off > end_off:
        raise ValueError(f"edit start offset {start_off} exceeds end offset {end_off}")
    return start_off, end_off


def apply_edits(source: str, edits: Sequence[SourceEdit]) -> str:
    """Apply non-overlapping span-based *edits* to *source* and return the result.

    Edits are validated for bounds and non-overlap, then applied in reverse
    character-offset order so earlier spans remain valid. Raises ``ValueError``
    on out-of-range coordinates or overlapping spans.
    """
    if not edits:
        return source
    raw_lines = split_source_lines(source, keepends=True)
    line_starts = _build_line_starts(raw_lines)
    positioned = [
        (*_edit_offsets(edit, raw_lines, line_starts), idx, edit)
        for idx, edit in enumerate(edits)
    ]
    positioned.sort(key=lambda item: (item[0], item[1], item[2]))
    for prev, curr in zip(positioned, positioned[1:], strict=False):
        if prev[1] > curr[0]:
            raise ValueError(
                f"overlapping edits at offset {curr[0]} "
                f"({prev[3].rule} vs {curr[3].rule})"
            )
    updated = source
    for start_off, end_off, _idx, edit in reversed(positioned):
        updated = updated[:start_off] + edit.replacement + updated[end_off:]
    return updated


def _lex_source_lines(lines: list[str], fixed_lines: list[bool]) -> list[Token]:
    """Tokenize *lines* respecting per-line fixed/free reference format."""
    if not lines:
        return []
    if all(fixed_lines):
        return _filter_fixed_comment_tokens(
            CobolLexer("\n".join(lines), free_form=False).tokenize(),
            lines,
            fixed_lines,
        )
    if not any(fixed_lines):
        return CobolLexer("\n".join(lines), free_form=True).tokenize()
    # Mixed >>SOURCE FORMAT FIXED/FREE: tokenize each line with its own mode.
    out: list[Token] = []
    for index, line in enumerate(lines):
        if fixed_lines[index]:
            if indicator(line) in ALL_COMMENT_INDICATORS:
                continue
            code = line[TEXT_START_COL - 1 : TEXT_END_COL]
            lexer = CobolLexer(code, free_form=True)
            for tok in lexer.tokenize():
                if tok.type in (TokenType.EOF, TokenType.NEWLINE):
                    continue
                tok.location.line = index + 1
                tok.location.column += TEXT_START_COL - 1
                out.append(tok)
        else:
            lexer = CobolLexer(line, free_form=True)
            for tok in lexer.tokenize():
                if tok.type in (TokenType.EOF, TokenType.NEWLINE):
                    continue
                tok.location.line = index + 1
                out.append(tok)
    return out


def _filter_fixed_comment_tokens(
    tokens: list[Token], lines: list[str], fixed_lines: list[bool]
) -> list[Token]:
    """Drop tokens originating on fixed-format debug/version comment lines."""
    kept: list[Token] = []
    for tok in tokens:
        ln = tok.location.line
        if (
            1 <= ln <= len(lines)
            and fixed_lines[ln - 1]
            and indicator(lines[ln - 1]) in ALL_COMMENT_INDICATORS
        ):
            continue
        kept.append(tok)
    return kept


def _build_layout(source: str, fixed_format: bool | None) -> _SourceLayout:
    raw_lines = split_source_lines(source, keepends=True)
    lines = [raw.rstrip("\r\n") for raw in raw_lines]
    is_fixed = (
        bool(fixed_format)
        if fixed_format is not None
        else detect_fixed_format(strip_compiler_directives(source))
    )
    free_flags = free_format_flags(lines, initial_free=not is_fixed)
    fixed_lines = [not flag for flag in free_flags]
    tokens = [
        tok
        for tok in _lex_source_lines(lines, fixed_lines)
        if tok.type not in _TRIVIAL_TOKENS
    ]
    by_line: dict[int, list[Token]] = {}
    for tok in tokens:
        by_line.setdefault(tok.location.line, []).append(tok)
    return _SourceLayout(
        source=source,
        lines=lines,
        raw_lines=raw_lines,
        line_starts=_build_line_starts(raw_lines),
        line_ending=_detect_line_ending(raw_lines),
        fixed_lines=fixed_lines,
        tokens=tokens,
        tokens_by_line=by_line,
    )


def _same_file(first: str, second: str) -> bool:
    try:
        return Path(first).resolve() == Path(second).resolve()
    except OSError:
        return first == second


def _copybook_origin_reason(
    finding: LintFinding,
    source_file: str | None,
    source_map: dict[int, tuple[str, int]] | None,
) -> str | None:
    """Return a skip reason if *finding* originates in an expanded copybook."""
    if source_file and finding.origin_file:
        if not _same_file(finding.origin_file, source_file):
            return (
                f"finding originates in copybook {finding.origin_file}; "
                "refusing to edit copybook"
            )
    if source_map and finding.location is not None:
        mapped = source_map.get(finding.location.line)
        if (
            mapped is not None
            and source_file
            and not _same_file(mapped[0], source_file)
        ):
            return (
                f"finding originates in copybook {mapped[0]}; refusing to edit copybook"
            )
    return None


def _resolve_target_line(
    finding: LintFinding,
    source_map: dict[int, tuple[str, int]] | None,
) -> int | None:
    if finding.origin_line is not None:
        return finding.origin_line
    if finding.location is None:
        return None
    if source_map and finding.location.line in source_map:
        return source_map[finding.location.line][1]
    return finding.location.line


def _index_statements(ast: CobolProgram) -> dict[tuple[int, str], list[CobolStatement]]:
    """Map ``(expanded_line, statement_type)`` to statements across all units."""
    index: dict[tuple[int, str], list[CobolStatement]] = {}
    for unit in ast.program_units():
        proc = unit.procedure_division
        if proc is None:
            continue
        top: list[CobolStatement] = []
        for para in all_paragraphs(proc):
            top.extend(para.statements)
        for stmt in walk_statements(top):
            loc = getattr(stmt, "location", None)
            if loc is not None:
                index.setdefault((loc.line, stmt.statement_type), []).append(stmt)
    return index


def _find_statement(
    stmt_index: dict[tuple[int, str], list[CobolStatement]],
    finding: LintFinding,
    stmt_type: str,
) -> CobolStatement | None:
    if finding.location is None:
        return None
    candidates = stmt_index.get((finding.location.line, stmt_type), [])
    if len(candidates) == 1:
        return candidates[0]
    for stmt in candidates:
        if stmt.location.column == finding.location.column:
            return stmt
    return None


def _build_inline_replacement(
    layout: _SourceLayout,
    line_no: int,
    start_col: int,
    end_col: int,
    new_text: str,
    rule: str,
    description: str,
) -> tuple[SourceEdit | None, str | None]:
    """Build a single-line span edit preserving fixed-format cols 1-6 and 73-80."""
    body = layout.lines[line_no - 1]
    is_fixed = layout.fixed_lines[line_no - 1]
    if not is_fixed:
        return (
            SourceEdit(
                line_no, start_col, line_no, end_col, new_text, rule, description
            ),
            None,
        )
    if start_col < TEXT_START_COL or end_col - 1 > TEXT_END_COL:
        return None, "target span lies outside fixed-format columns 8-72"
    has_id_area = len(body) > TEXT_END_COL and bool(body[TEXT_END_COL:].strip())
    if has_id_area:
        code = body[TEXT_START_COL - 1 : TEXT_END_COL]
        rel_start = start_col - TEXT_START_COL
        rel_end = end_col - TEXT_START_COL
        replaced = code[:rel_start] + new_text + code[rel_end:]
        trimmed = replaced.rstrip(" ")
        code_width = TEXT_END_COL - TEXT_START_COL + 1
        if len(trimmed) > code_width:
            return None, "replacement would overflow fixed-format column 72"
        padded = trimmed.ljust(code_width)
        return (
            SourceEdit(
                line_no,
                TEXT_START_COL,
                line_no,
                TEXT_END_COL + 1,
                padded,
                rule,
                description,
            ),
            None,
        )
    new_body = body[: start_col - 1] + new_text + body[end_col - 1 :]
    if len(new_body.rstrip(" ")) > TEXT_END_COL:
        return None, "replacement would overflow fixed-format column 72"
    return (
        SourceEdit(line_no, start_col, line_no, end_col, new_text, rule, description),
        None,
    )


# ---------------------------------------------------------------------------
# Per-rule fixers
# ---------------------------------------------------------------------------


def _fix_line_length(
    layout: _SourceLayout, line_no: int
) -> tuple[SourceEdit | None, str | None]:
    """Trim trailing blanks beyond column 72 (or 80 with an id stamp)."""
    if not layout.fixed_lines[line_no - 1]:
        return None, "line is in free-format mode"
    body = layout.lines[line_no - 1]
    if len(body) <= TEXT_END_COL:
        return None, "line does not exceed column 72"
    next_is_cont = line_no < len(layout.lines) and is_fixed_continuation_line(
        layout.lines[line_no]
    )
    if not body[TEXT_END_COL:].strip():
        trim_from = (
            TEXT_END_COL if next_is_cont else min(len(body.rstrip(" \t")), TEXT_END_COL)
        )
        return (
            SourceEdit(
                line_no,
                trim_from + 1,
                line_no,
                len(body) + 1,
                "",
                "line-length",
                "Trim trailing blanks beyond column 72",
            ),
            None,
        )
    if len(body) > IDENTIFICATION_END_COL and not body[IDENTIFICATION_END_COL:].strip():
        return (
            SourceEdit(
                line_no,
                IDENTIFICATION_END_COL + 1,
                line_no,
                len(body) + 1,
                "",
                "line-length",
                "Trim trailing blanks beyond column 80",
            ),
            None,
        )
    return (
        None,
        "line has non-blank text past column 72; cannot safely trim without losing content",
    )


def _target_column_for_finding(
    finding: LintFinding,
    stmt: CobolStatement | None,
    layout: _SourceLayout,
    line_no: int,
) -> int | None:
    """Return the 1-based on-disk column for *finding* / *stmt*, or ``None``."""
    if finding.origin_column is not None:
        return finding.origin_column
    offset = (TEXT_START_COL - 1) if layout.fixed_lines[line_no - 1] else 0
    if stmt is not None and getattr(stmt, "location", None) is not None:
        return stmt.location.column + offset
    if finding.location is not None and getattr(finding, "column_known", True):
        return finding.location.column + offset
    return None


def _match_token_pair(
    line_tokens: list[Token],
    first_word: str,
    second_word: str,
    target_col: int | None = None,
) -> tuple[tuple[Token, Token, int] | None, str | None]:
    matches = [
        (first, second, idx + 1)
        for idx, (first, second) in enumerate(
            zip(line_tokens, line_tokens[1:], strict=False)
        )
        if first.type != TokenType.STRING_LITERAL
        and second.type != TokenType.STRING_LITERAL
        and first.value.upper() == first_word
        and second.value.upper() == second_word
    ]
    if not matches:
        return (
            None,
            f"{first_word} {second_word} does not appear as an adjacent pair on a single line",
        )
    if len(matches) == 1:
        return matches[0], None
    if target_col is not None:
        exact = [m for m in matches if m[0].location.column == target_col]
        if len(exact) == 1:
            return exact[0], None
    return (
        None,
        f"multiple {first_word} {second_word} statements share this line "
        "and cannot be disambiguated by column",
    )


def _preserve_case(original: str, upper_replacement: str) -> str:
    if original.islower():
        return upper_replacement.lower()
    return upper_replacement


def _fix_stop_run(
    layout: _SourceLayout,
    line_no: int,
    finding: LintFinding,
    stmt: CobolStatement | None,
) -> tuple[SourceEdit | None, str | None]:
    if isinstance(stmt, StopStatement) and stmt.returning:
        return None, "STOP RUN has RETURNING/GIVING clause; manual conversion required"
    line_tokens = layout.tokens_by_line.get(line_no, [])
    target_col = _target_column_for_finding(finding, stmt, layout, line_no)
    matched, reason = _match_token_pair(line_tokens, "STOP", "RUN", target_col)
    if matched is None:
        return None, reason
    stop_tok, run_tok, run_idx = matched
    if run_idx + 1 < len(line_tokens) and line_tokens[run_idx + 1].value.upper() in (
        "RETURNING",
        "GIVING",
    ):
        return None, "STOP RUN has RETURNING/GIVING clause; manual conversion required"
    start_col = stop_tok.location.column
    end_col = run_tok.location.column + len(run_tok.value)
    replacement = _preserve_case(stop_tok.value, "GOBACK")
    return _build_inline_replacement(
        layout,
        line_no,
        start_col,
        end_col,
        replacement,
        "stop-run-in-subprogram",
        f"Replace STOP RUN with {replacement}",
    )


def _find_matching_end_evaluate(
    layout: _SourceLayout, eval_line: int
) -> tuple[Token | None, Token | None, int | None]:
    """Return ``(eval_tok, end_eval_tok, first_when_col)`` for EVALUATE on *eval_line*."""
    start_idx = next(
        (
            i
            for i, tok in enumerate(layout.tokens)
            if tok.location.line == eval_line
            and tok.type != TokenType.STRING_LITERAL
            and tok.value.upper() == "EVALUATE"
        ),
        None,
    )
    if start_idx is None:
        return None, None, None
    eval_tok = layout.tokens[start_idx]
    depth = 0
    first_when_col: int | None = None
    for tok in layout.tokens[start_idx:]:
        if tok.type == TokenType.STRING_LITERAL:
            continue
        upper = tok.value.upper()
        if upper == "EVALUATE":
            depth += 1
        elif upper == "WHEN" and depth == 1 and first_when_col is None:
            first_when_col = tok.location.column
        elif upper == "END-EVALUATE":
            depth -= 1
            if depth == 0:
                return eval_tok, tok, first_when_col
        elif tok.type == TokenType.PERIOD and depth > 0:
            return eval_tok, None, first_when_col
    return eval_tok, None, first_when_col


def _fix_evaluate_other(
    layout: _SourceLayout,
    line_no: int,
    stmt: CobolStatement | None,
) -> tuple[SourceEdit | None, str | None]:
    if not isinstance(stmt, EvaluateStatement) or stmt.default_when is not None:
        return None, "EVALUATE statement not found or already has WHEN OTHER"
    eval_tok, end_tok, when_col = _find_matching_end_evaluate(layout, line_no)
    if eval_tok is None or end_tok is None:
        return None, "EVALUATE has no explicit END-EVALUATE scope terminator"
    end_line = end_tok.location.line
    end_line_tokens = layout.tokens_by_line.get(end_line, [])
    if not end_line_tokens or end_line_tokens[0] is not end_tok:
        return (
            None,
            "END-EVALUATE shares a line with preceding code; refusing unsafe insertion",
        )
    phrase = _preserve_case(eval_tok.value, "WHEN OTHER CONTINUE")
    is_fixed = layout.fixed_lines[end_line - 1]
    preferred_col = when_col if when_col is not None else end_tok.location.column + 4
    insert_col = _choose_evaluate_other_col(
        preferred_col, end_tok.location.column, len(phrase), is_fixed
    )
    if insert_col is None:
        return (
            None,
            "inserting WHEN OTHER CONTINUE would exceed fixed-format column 72",
        )
    inserted = f"{' ' * (insert_col - 1)}{phrase}{layout.line_ending}"
    return (
        SourceEdit(
            end_line,
            1,
            end_line,
            1,
            inserted,
            "evaluate-other",
            f"Insert {phrase} before END-EVALUATE",
        ),
        None,
    )


def _choose_evaluate_other_col(
    preferred_col: int, end_col: int, phrase_len: int, is_fixed: bool
) -> int | None:
    if not is_fixed:
        return max(preferred_col, 1)
    for candidate in (max(preferred_col, AREA_B_COL), max(end_col, AREA_B_COL)):
        if candidate - 1 + phrase_len <= TEXT_END_COL:
            return candidate
    return None


def _enclosing_block_container(stmt: CobolStatement) -> tuple[_BlockKey, int] | None:
    """Return ``(block_key, statement_count)`` for *stmt*'s enclosing clause body."""
    parent = getattr(stmt, "parent", None)
    if parent is None:
        return None
    for body in iter_clause_bodies(parent):
        if any(s is stmt for s in body.statements):
            return (id(parent), body.attr, body.position), len(body.statements)
    parent_stmts = getattr(parent, "statements", None)
    if (
        isinstance(parent_stmts, list)
        and getattr(parent, "node_type", None) == "WhenClause"
        and any(s is stmt for s in parent_stmts)
    ):
        return (id(parent), "when_statements", None), len(parent_stmts)
    return None


def _previous_code_line_ends_with_period(layout: _SourceLayout, line_no: int) -> bool:
    for prev_line in range(line_no - 1, 0, -1):
        toks = layout.tokens_by_line.get(prev_line)
        if toks:
            return toks[-1].type == TokenType.PERIOD
    return True


def _is_ref_word(tok: Token) -> bool:
    """True when *tok* can be a COBOL data-item name in a MOVE reference."""
    if tok.type == TokenType.IDENTIFIER:
        return True
    if not tok.value or not tok.value[0].isalnum():
        return False
    if tok.type in (
        TokenType.PERIOD,
        TokenType.LEFT_PAREN,
        TokenType.RIGHT_PAREN,
        TokenType.COMMA,
        TokenType.COLON,
        TokenType.STRING_LITERAL,
    ):
        return False
    return tok.value.upper() not in ("MOVE", "TO", "OF", "IN")


def _consume_paren_group(toks: list[Token], start: int) -> int | None:
    """Consume a balanced ``(...)`` group starting at *start*."""
    depth = 1
    idx = start + 1
    while idx < len(toks) and depth > 0:
        if toks[idx].type == TokenType.LEFT_PAREN:
            depth += 1
        elif toks[idx].type == TokenType.RIGHT_PAREN:
            depth -= 1
        idx += 1
    return idx if depth == 0 else None


def _consume_data_ref(toks: list[Token], start: int) -> int | None:
    """Consume one ``NAME [(OF|IN NAME)*] [(...)...]`` data reference."""
    n = len(toks)
    if start >= n or not _is_ref_word(toks[start]):
        return None
    idx = start + 1
    while (
        idx + 1 < n
        and toks[idx].value.upper() in ("OF", "IN")
        and _is_ref_word(toks[idx + 1])
    ):
        idx += 2
    while idx < n and toks[idx].type == TokenType.LEFT_PAREN:
        next_idx = _consume_paren_group(toks, idx)
        if next_idx is None:
            return None
        idx = next_idx
    return idx


def _is_standalone_self_move_line(layout: _SourceLayout, line_no: int) -> str | None:
    """Return a skip reason if *line_no* is not strictly ``MOVE <src> TO <dst> [.]``."""
    toks = layout.tokens_by_line.get(line_no, [])
    if not toks or toks[0].value.upper() != "MOVE":
        return "MOVE is not standalone on its line"
    after_src = _consume_data_ref(toks, 1)
    if (
        after_src is None
        or after_src >= len(toks)
        or toks[after_src].value.upper() != "TO"
    ):
        return "MOVE statement spans multiple lines or has an unexpected shape"
    after_dst = _consume_data_ref(toks, after_src + 1)
    if after_dst is None:
        return "MOVE target does not appear on the same line"
    trailing_period = after_dst == len(toks) - 1 and toks[-1].type == TokenType.PERIOD
    if after_dst != len(toks) and not trailing_period:
        return "another token or statement follows MOVE on the same line"
    if trailing_period and not _previous_code_line_ends_with_period(layout, line_no):
        return "MOVE line carries a sentence-ending period for preceding statements"
    return None


def _fix_self_assignment(
    layout: _SourceLayout,
    line_no: int,
    stmt: CobolStatement | None,
    removed_in_block: dict[_BlockKey, int],
) -> tuple[SourceEdit | None, str | None, _BlockKey | None]:
    if not isinstance(stmt, MoveStatement) or len(stmt.targets) != 1:
        return None, "MOVE has multiple targets; cannot safely comment out line", None
    container = _enclosing_block_container(stmt)
    block_key: _BlockKey | None = None
    if container is not None:
        block_key, total = container
        if total - removed_in_block.get(block_key, 0) <= 1:
            return (
                None,
                "MOVE is the only remaining statement in its block; "
                "commenting it out would leave an empty block",
                None,
            )
    reason = _is_standalone_self_move_line(layout, line_no)
    if reason is not None:
        return None, reason, None
    body = layout.lines[line_no - 1]
    if layout.fixed_lines[line_no - 1]:
        if len(body) < INDICATOR_COL:
            return None, "fixed-format line is shorter than column 7", None
        return (
            SourceEdit(
                line_no,
                INDICATOR_COL,
                line_no,
                INDICATOR_COL + 1,
                "*",
                "self-assignment",
                "Comment out standalone self-assignment MOVE",
            ),
            None,
            block_key,
        )
    first_non_space = len(body) - len(body.lstrip(" \t")) + 1
    return (
        SourceEdit(
            line_no,
            first_non_space,
            line_no,
            first_non_space,
            "*> ",
            "self-assignment",
            "Comment out standalone self-assignment MOVE",
        ),
        None,
        block_key,
    )


def _plan_finding_edit(
    finding: LintFinding,
    layout: _SourceLayout,
    stmt_index: dict[tuple[int, str], list[CobolStatement]],
    line_no: int,
    removed_in_block: dict[_BlockKey, int],
) -> tuple[SourceEdit | None, str | None, _BlockKey | None]:
    if finding.rule == "line-length":
        edit, reason = _fix_line_length(layout, line_no)
        return edit, reason, None
    if finding.rule == "stop-run-in-subprogram":
        edit, reason = _fix_stop_run(
            layout, line_no, finding, _find_statement(stmt_index, finding, "STOP")
        )
        return edit, reason, None
    if finding.rule == "evaluate-other":
        edit, reason = _fix_evaluate_other(
            layout, line_no, _find_statement(stmt_index, finding, "EVALUATE")
        )
        return edit, reason, None
    if finding.rule == "self-assignment":
        return _fix_self_assignment(
            layout,
            line_no,
            _find_statement(stmt_index, finding, "MOVE"),
            removed_in_block,
        )
    return None, f"rule '{finding.rule}' has no deterministic autofix", None


def _add_if_non_overlapping(
    edit: SourceEdit,
    layout: _SourceLayout,
    accepted: list[tuple[int, int, SourceEdit]],
) -> bool:
    start_off, end_off = _edit_offsets(edit, layout.raw_lines, layout.line_starts)
    for prev_start, prev_end, _prev_edit in accepted:
        if prev_start < end_off and start_off < prev_end:
            return False
        if start_off == end_off and prev_start == prev_end and start_off == prev_start:
            return False
    accepted.append((start_off, end_off, edit))
    return True


def _select_fix_rules(rules: Iterable[str] | None) -> set[str]:
    if rules is None:
        return set(_FIXABLE_SET)
    return {r for r in rules if r in _FIXABLE_SET}


def fix_lint_report(
    source: str,
    ast: CobolProgram,
    report: LintReport,
    *,
    rules: Iterable[str] | None = None,
    source_file: str | None = None,
    source_map: dict[int, tuple[str, int]] | None = None,
    fixed_format: bool | None = None,
) -> tuple[str, FixSummary]:
    """Compute and apply safe deterministic autofixes for *report* on *source*.

    Returns ``(fixed_source, summary)``. Neither *ast* nor *report* is mutated.
    """
    selected = _select_fix_rules(rules)
    layout = _build_layout(source, fixed_format)
    stmt_index = _index_statements(ast)
    summary = FixSummary(caveats=list(dict.fromkeys(input_caveats(ast))))
    accepted: list[tuple[int, int, SourceEdit]] = []
    removed_in_block: dict[_BlockKey, int] = {}

    for finding in report.findings:
        _process_finding(
            finding,
            selected,
            layout,
            stmt_index,
            source_file,
            source_map,
            accepted,
            removed_in_block,
            summary,
        )

    fixed_source = apply_edits(source, summary.edits)
    return fixed_source, summary


def _process_finding(
    finding: LintFinding,
    selected: set[str],
    layout: _SourceLayout,
    stmt_index: dict[tuple[int, str], list[CobolStatement]],
    source_file: str | None,
    source_map: dict[int, tuple[str, int]] | None,
    accepted: list[tuple[int, int, SourceEdit]],
    removed_in_block: dict[_BlockKey, int],
    summary: FixSummary,
) -> None:
    line_no = _resolve_target_line(finding, source_map)
    if finding.rule == "next-sentence":
        summary.skipped.append(
            SkippedFinding(
                finding.rule,
                line_no,
                "replacing NEXT SENTENCE with CONTINUE changes runtime control flow; "
                "manual fix required",
                finding.symbol,
            )
        )
        return
    if finding.rule not in _FIXABLE_SET:
        summary.skipped.append(
            SkippedFinding(
                finding.rule,
                line_no,
                f"rule '{finding.rule}' has no deterministic autofix",
                finding.symbol,
            )
        )
        return
    if finding.rule not in selected:
        summary.skipped.append(
            SkippedFinding(
                finding.rule,
                line_no,
                f"rule '{finding.rule}' excluded by rule filter",
                finding.symbol,
            )
        )
        return
    copybook_reason = _copybook_origin_reason(finding, source_file, source_map)
    if copybook_reason is not None:
        summary.skipped.append(
            SkippedFinding(finding.rule, line_no, copybook_reason, finding.symbol)
        )
        return
    if line_no is None or not (1 <= line_no <= len(layout.lines)):
        summary.skipped.append(
            SkippedFinding(
                finding.rule,
                line_no,
                "finding has no usable source line in this file",
                finding.symbol,
            )
        )
        return
    edit, reason, block_key = _plan_finding_edit(
        finding, layout, stmt_index, line_no, removed_in_block
    )
    if edit is None:
        summary.skipped.append(
            SkippedFinding(
                finding.rule, line_no, reason or "not safely fixable", finding.symbol
            )
        )
        return
    if not _add_if_non_overlapping(edit, layout, accepted):
        summary.skipped.append(
            SkippedFinding(
                finding.rule,
                line_no,
                "edit overlaps an earlier planned edit on the same span",
                finding.symbol,
            )
        )
        return
    if block_key is not None:
        removed_in_block[block_key] = removed_in_block.get(block_key, 0) + 1
    summary.edits.append(edit)
    summary.fixed_by_rule[finding.rule] = summary.fixed_by_rule.get(finding.rule, 0) + 1


__all__ = [
    "FIXABLE_RULES",
    "FixSummary",
    "SkippedFinding",
    "SourceEdit",
    "apply_edits",
    "fix_lint_report",
]
