"""Formatters for PROCEDURE DIVISION headers, sections, paragraphs, and statements.

Collaborator of :mod:`.formatter`. Every function stays at or below McCabe
complexity 12, avoids string literals for :class:`ClauseAttr` body names, and
splits multi-line text exclusively through :func:`split_source_lines`.
"""

from __future__ import annotations

import re
from collections.abc import Callable
from typing import TYPE_CHECKING, Any

from lucille.core.lines import split_source_lines

from ..models.exec_statements import ExecCicsStatement, ExecImsStatement
from ..models.program import CobolDivision, CobolParagraph, CobolSection
from ..models.sql_statements import ExecSQLStatement
from ..models.statements import (
    HANDLER_CLAUSE_PHRASES,
    AddStatement,
    AllocateStatement,
    AlterStatement,
    ArithmeticExpression,
    CallStatement,
    CancelStatement,
    ClauseAttr,
    CobolExpression,
    CobolStatement,
    CommitStatement,
    ComputeStatement,
    ConditionalExpression,
    ContinueStatement,
    CopyStatement,
    DisableStatement,
    DisplayStatement,
    DivideStatement,
    EjectStatement,
    EnableStatement,
    EntryStatement,
    EvaluateStatement,
    ExitStatement,
    FreeStatement,
    GenerateStatement,
    GobackStatement,
    GoStatement,
    IfStatement,
    InitializeStatement,
    InitiateStatement,
    InspectStatement,
    InvokeStatement,
    IOAcceptStatement,
    IOCloseStatement,
    IODeleteStatement,
    IOOpenStatement,
    IOReadStatement,
    IORewriteStatement,
    IOStartStatement,
    IOUnlockStatement,
    IOWriteStatement,
    MergeStatement,
    MoveStatement,
    MultiplyStatement,
    NextSentenceStatement,
    OnStatement,
    PerformStatement,
    PurgeStatement,
    RaiseStatement,
    ReceiveStatement,
    ReleaseStatement,
    ResumeStatement,
    ReturnStatement,
    RollbackStatement,
    SearchStatement,
    SendStatement,
    SetStatement,
    SkipStatement,
    SortStatement,
    StopStatement,
    StringStatement,
    SubtractStatement,
    SuppressStatement,
    TerminateStatement,
    UnstringStatement,
    UseStatement,
    ValidateStatement,
    WhenClause,
    XmlJsonStatement,
    iter_clause_bodies,
)
from ..models.statements.base import FunctionCall, LogicalExpression
from ..models.statements.call import CallParameter

if TYPE_CHECKING:
    from .formatter import FormatWriter

_COMPARISON_OPS: dict[str, str] = {
    "EQUAL": "=",
    "GREATER": ">",
    "LESS": "<",
    "GREATER_OR_EQUAL": ">=",
    "LESS_OR_EQUAL": "<=",
}

# Scope terminators used when a statement carries handler clauses.
_HANDLER_END_WORDS: dict[type[CobolStatement], str] = {
    AddStatement: "END-ADD",
    SubtractStatement: "END-SUBTRACT",
    MultiplyStatement: "END-MULTIPLY",
    DivideStatement: "END-DIVIDE",
    ComputeStatement: "END-COMPUTE",
    CallStatement: "END-CALL",
    IOReadStatement: "END-READ",
    IOWriteStatement: "END-WRITE",
    IORewriteStatement: "END-REWRITE",
    IODeleteStatement: "END-DELETE",
    IOStartStatement: "END-START",
    IOAcceptStatement: "END-ACCEPT",
    StringStatement: "END-STRING",
    UnstringStatement: "END-UNSTRING",
    ReturnStatement: "END-RETURN",
    ReceiveStatement: "END-RECEIVE",
}


# ---------------------------------------------------------------------------
# PROCEDURE DIVISION structure
# ---------------------------------------------------------------------------


def format_procedure_division(writer: FormatWriter, division: CobolDivision) -> None:
    """Emit PROCEDURE DIVISION header, declaratives, sections, and paragraphs."""
    writer.emit_area_a(_procedure_header(writer, division))

    sections = list(division._sections.values())
    declaratives = [sec for sec in sections if sec.is_declarative]
    regular_sections = [sec for sec in sections if not sec.is_declarative]

    if declaratives:
        writer.emit_area_a(f"{writer.kw('DECLARATIVES')}.")
        for sec in declaratives:
            _format_proc_section(writer, sec)
        writer.emit_area_a(f"{writer.kw('END DECLARATIVES')}.")

    for idx, para in enumerate(division.paragraphs):
        if idx > 0 or declaratives:
            writer.blank_line()
        _format_paragraph(writer, para)

    for idx, sec in enumerate(regular_sections):
        if idx > 0 or division.paragraphs or declaratives:
            writer.blank_line()
        _format_proc_section(writer, sec)


def _procedure_header(writer: FormatWriter, division: CobolDivision) -> str:
    parts = [writer.kw("PROCEDURE DIVISION")]
    using_params = division.get_metadata("using_parameters") or []
    using_modes = division.get_metadata("using_parameter_modes") or {}
    if using_params:
        parts.append(writer.kw("USING"))
        last_mode = "REFERENCE"
        for idx, name in enumerate(using_params):
            param_name = str(name)
            mode = _resolve_using_mode(using_modes, param_name, idx)
            if mode != last_mode:
                parts.append(f"{writer.kw('BY')} {writer.kw(mode)}")
                last_mode = mode
            parts.append(writer.ident(param_name))
    returning = division.get_metadata("returning_parameter")
    if returning:
        parts.append(f"{writer.kw('RETURNING')} {writer.ident(str(returning))}")
    return " ".join(parts) + "."


def _resolve_using_mode(modes: Any, name: str, idx: int) -> str:
    if isinstance(modes, dict):
        raw = modes.get(name) or modes.get(name.upper())
        return str(raw).upper() if raw else "REFERENCE"
    if isinstance(modes, list) and idx < len(modes) and modes[idx]:
        return str(modes[idx]).upper()
    return "REFERENCE"


def _format_proc_section(writer: FormatWriter, section: CobolSection) -> None:
    writer.emit_area_a(
        f"{writer.ident(section.section_name or '')} {writer.kw('SECTION')}."
    )
    for idx, para in enumerate(section.paragraphs):
        if idx > 0 and para.paragraph_name:
            writer.blank_line()
        _format_paragraph(writer, para)


def _contains_next_sentence(stmt: CobolStatement) -> bool:
    """Return True if *stmt* or any nested clause body contains NEXT SENTENCE."""
    if isinstance(stmt, NextSentenceStatement):
        return True
    for body in iter_clause_bodies(stmt, include_loops=True):
        if any(_contains_next_sentence(child) for child in body.statements):
            return True
    return False


def _starts_open_next_sentence(stmt: CobolStatement) -> bool:
    """True when *stmt* contains NEXT SENTENCE and did NOT terminate its sentence."""
    if isinstance(stmt, NextSentenceStatement) or not _contains_next_sentence(stmt):
        return False
    if isinstance(stmt, IfStatement):
        return bool(stmt.ended_by_end_if and not stmt.period_after_end_if)
    return True


def _closes_open_sentence(stmt: CobolStatement) -> bool:
    """True when *stmt* is known from the AST to end the enclosing sentence."""
    if isinstance(stmt, IfStatement):
        return bool(stmt.period_after_end_if or not stmt.ended_by_end_if)
    return False


def _format_paragraph(writer: FormatWriter, paragraph: CobolParagraph) -> None:
    if paragraph.paragraph_name:
        writer.emit_area_a(f"{writer.ident(paragraph.paragraph_name)}.")
    stmts = paragraph.statements
    last_idx = len(stmts) - 1
    in_open_ns_sentence = False
    for idx, stmt in enumerate(stmts):
        is_last = idx == last_idx
        if not is_last and _starts_open_next_sentence(stmt):
            in_open_ns_sentence = True
            format_statement(writer, stmt, depth=0, top_level=False)
        elif in_open_ns_sentence:
            closes = is_last or _closes_open_sentence(stmt)
            format_statement(writer, stmt, depth=0, top_level=closes)
            if closes:
                in_open_ns_sentence = False
        else:
            format_statement(writer, stmt, depth=0, top_level=True)


# ---------------------------------------------------------------------------
# Expression / condition rendering
# ---------------------------------------------------------------------------


def _format_condition(writer: FormatWriter, expr: CobolExpression | None) -> str:
    if expr is None:
        return ""
    if isinstance(expr, LogicalExpression):
        return _format_logical(writer, expr)
    if isinstance(expr, FunctionCall):
        args = ", ".join(_format_expr_value(writer, a) for a in expr.arguments)
        return f"{writer.kw('FUNCTION')} {writer.ident(expr.function_name)}({args})"
    if isinstance(expr, ArithmeticExpression):
        left = _format_expr_value(writer, expr.left_operand)
        right = _format_expr_value(writer, expr.right_operand)
        return (
            f"({left} {expr.operator} {right})" if right else f"{expr.operator}{left}"
        )
    if isinstance(expr, ConditionalExpression):
        rendered = _format_conditional(writer, expr)
        if rendered is not None:
            return rendered
    if expr.operands:
        return writer.expr(expr.operands[0])
    raw = expr.get_metadata("raw_condition")
    return writer.expr(str(raw)) if raw else ""


def _format_logical(writer: FormatWriter, expr: LogicalExpression) -> str:
    op = writer.kw(expr.operator)
    left = _format_condition(writer, expr.left_condition)
    if expr.right_condition is None:
        if isinstance(expr.left_condition, LogicalExpression):
            return f"{op} ({left})"
        return f"{op} {left}".strip()
    if isinstance(expr.left_condition, LogicalExpression):
        left = f"({left})"
    right = _format_condition(writer, expr.right_condition)
    if isinstance(expr.right_condition, LogicalExpression):
        right = f"({right})"
    return f"{left} {op} {right}".strip()


def _format_conditional(
    writer: FormatWriter, expr: ConditionalExpression
) -> str | None:
    if expr.left_operand is None:
        return None
    left = _format_expr_value(writer, expr.left_operand)
    if expr.operator == "NOT_EQUAL":
        right = _format_expr_value(writer, expr.right_operand)
        return f"{left} {writer.kw('NOT')} = {right}".strip()
    symbol = _COMPARISON_OPS.get(expr.operator)
    if symbol is not None:
        right = _format_expr_value(writer, expr.right_operand)
        return f"{left} {symbol} {right}".strip()
    if expr.operator == "CONDITION_NAME":
        return left
    if expr.operator.startswith("IS"):
        return f"{left} {writer.expr(expr.operator)}"
    return None


def _format_expr_value(
    writer: FormatWriter, operand: str | CobolExpression | None
) -> str:
    if operand is None:
        return ""
    if isinstance(operand, str):
        return writer.literal_or_ident(operand)
    return _format_condition(writer, operand)


# ---------------------------------------------------------------------------
# Handler clause & nested body helpers
# ---------------------------------------------------------------------------


def _emit_body(
    writer: FormatWriter, statements: list[CobolStatement], depth: int
) -> None:
    for stmt in statements:
        format_statement(writer, stmt, depth=depth, top_level=False)


def _emit_with_handlers(
    writer: FormatWriter,
    stmt: CobolStatement,
    header: str,
    depth: int,
    top_level: bool,
    end_word: str | None = None,
) -> None:
    """Emit *header*, any handler clause bodies, and a scope terminator if needed."""
    handlers = [
        body
        for body in iter_clause_bodies(stmt, include_loops=False)
        if body.kind == "handler" and body.statements
    ]
    dot = "." if top_level else ""
    if not handlers:
        writer.emit_area_b(f"{header}{dot}", depth=depth)
        return

    writer.emit_area_b(header, depth=depth)
    for body in handlers:
        phrase = HANDLER_CLAUSE_PHRASES.get(body.attr, body.attr.upper())
        writer.emit_area_b(writer.kw(phrase), depth=depth + 1)
        _emit_body(writer, body.statements, depth=depth + 2)

    terminator = end_word or _HANDLER_END_WORDS.get(type(stmt))
    if terminator:
        writer.emit_area_b(f"{writer.kw(terminator)}{dot}", depth=depth)
    elif dot:
        writer.emit_area_b(dot, depth=depth)


def _with_rounding(writer: FormatWriter, stmt: Any, target: str) -> str:
    rendered = writer.literal_or_ident(target)
    phrase = stmt.rounding_of(target)
    return f"{rendered} {writer.kw(phrase)}" if phrase else rendered


# ---------------------------------------------------------------------------
# Statement formatters — Data & Arithmetic
# ---------------------------------------------------------------------------


def _fmt_move(
    writer: FormatWriter, stmt: MoveStatement, depth: int, top_level: bool
) -> None:
    dot = "." if top_level else ""
    corr = f" {writer.kw('CORRESPONDING')}" if stmt.is_corresponding else ""
    src = writer.literal_or_ident(stmt.source or "")
    targets = " ".join(writer.literal_or_ident(t) for t in stmt.targets)
    writer.emit_area_b(
        f"{writer.kw('MOVE')}{corr} {src} {writer.kw('TO')} {targets}{dot}",
        depth=depth,
    )


def _fmt_compute(
    writer: FormatWriter, stmt: ComputeStatement, depth: int, top_level: bool
) -> None:
    targets = " ".join(_with_rounding(writer, stmt, t) for t in stmt.targets)
    expr_str = (
        _format_condition(writer, stmt.expression)
        if isinstance(stmt.expression, CobolExpression)
        else writer.expr(str(stmt.expression or ""))
    )
    header = f"{writer.kw('COMPUTE')} {targets} = {expr_str}".strip()
    _emit_with_handlers(writer, stmt, header, depth, top_level)


def _fmt_add_subtract(
    writer: FormatWriter,
    stmt: AddStatement | SubtractStatement,
    depth: int,
    top_level: bool,
) -> None:
    verb = "ADD" if isinstance(stmt, AddStatement) else "SUBTRACT"
    prep = "TO" if isinstance(stmt, AddStatement) else "FROM"
    sources = list(stmt.source_operands or []) or [
        o for o in stmt.operands if o not in stmt.targets + stmt.givings
    ]
    parts = [writer.kw(verb)]
    if stmt.is_corresponding:
        parts.append(writer.kw("CORRESPONDING"))
    parts.extend(writer.literal_or_ident(s) for s in sources)
    if stmt.targets:
        parts.append(writer.kw(prep))
        if stmt.givings:
            parts.extend(writer.literal_or_ident(t) for t in stmt.targets)
        else:
            parts.extend(_with_rounding(writer, stmt, t) for t in stmt.targets)
    if stmt.givings:
        parts.append(writer.kw("GIVING"))
        parts.extend(_with_rounding(writer, stmt, g) for g in stmt.givings)
    _emit_with_handlers(writer, stmt, " ".join(parts), depth, top_level)


def _fmt_multiply_divide(
    writer: FormatWriter,
    stmt: MultiplyStatement | DivideStatement,
    depth: int,
    top_level: bool,
) -> None:
    if isinstance(stmt, DivideStatement):
        verb = "DIVIDE"
        prep = stmt.division_mode or "INTO"
        remainder = stmt.remainder
    else:
        verb = "MULTIPLY"
        prep = "BY"
        remainder = None
    parts = [writer.kw(verb)]
    if stmt.givings:
        results: list[str | None] = [*stmt.givings, remainder]
        sources = list(stmt.source_operands or []) or [
            o for o in stmt.operands if o not in results
        ]
        if len(sources) >= 2:
            parts.extend(
                [
                    writer.literal_or_ident(sources[0]),
                    writer.kw(prep),
                    writer.literal_or_ident(sources[1]),
                ]
            )
        elif sources:
            parts.append(writer.literal_or_ident(sources[0]))
        parts.append(writer.kw("GIVING"))
        parts.extend(_with_rounding(writer, stmt, g) for g in stmt.givings)
        if remainder:
            parts.append(
                f"{writer.kw('REMAINDER')} {writer.literal_or_ident(remainder)}"
            )
    else:
        src = (
            stmt.source_operands[0]
            if stmt.source_operands
            else (stmt.operands[0] if stmt.operands else "")
        )
        targets = stmt.targets or ([stmt.target] if stmt.target else [])
        parts.extend([writer.literal_or_ident(src), writer.kw(prep)])
        parts.extend(_with_rounding(writer, stmt, t) for t in targets)
    _emit_with_handlers(writer, stmt, " ".join(parts), depth, top_level)


# ---------------------------------------------------------------------------
# Statement formatters — Control Flow
# ---------------------------------------------------------------------------


def _fmt_if(
    writer: FormatWriter, stmt: IfStatement, depth: int, top_level: bool
) -> None:
    dot = "." if top_level else ""
    if isinstance(stmt, OnStatement):
        head = f"{writer.kw('ON')} {stmt.on_count or '1'}"
        if stmt.every:
            head += f" {writer.kw('AND EVERY')} {stmt.every}"
        if stmt.until:
            head += f" {writer.kw('UNTIL')} {stmt.until}"
    else:
        cond = _format_condition(writer, stmt.condition)
        head = f"{writer.kw('IF')} {cond}".strip()

    writer.emit_area_b(head, depth=depth)
    if stmt.then_statements:
        _emit_body(writer, stmt.then_statements, depth=depth + 1)
    if stmt.else_statements:
        writer.emit_area_b(writer.kw("ELSE"), depth=depth)
        _emit_body(writer, stmt.else_statements, depth=depth + 1)
    if not isinstance(stmt, OnStatement):
        writer.emit_area_b(f"{writer.kw('END-IF')}{dot}", depth=depth)
    elif dot:
        writer.emit_area_b(dot, depth=depth)


def _fmt_evaluate(
    writer: FormatWriter, stmt: EvaluateStatement, depth: int, top_level: bool
) -> None:
    dot = "." if top_level else ""
    also = f" {writer.kw('ALSO')} "
    subjects = also.join(_format_expr_value(writer, s) for s in stmt.subjects)
    writer.emit_area_b(f"{writer.kw('EVALUATE')} {subjects}".strip(), depth=depth)

    for clause in stmt.when_clauses:
        _fmt_when_clause(writer, clause, depth + 1)
    if stmt.default_when is not None:
        writer.emit_area_b(writer.kw("WHEN OTHER"), depth=depth + 1)
        _emit_body(writer, stmt.default_when.statements, depth=depth + 2)

    writer.emit_area_b(f"{writer.kw('END-EVALUATE')}{dot}", depth=depth)


def _fmt_when_clause(writer: FormatWriter, clause: WhenClause, depth: int) -> None:
    also = f" {writer.kw('ALSO')} "
    selectors = also.join(_format_selector(writer, sel) for sel in clause.selectors)
    writer.emit_area_b(f"{writer.kw('WHEN')} {selectors}".strip(), depth=depth)
    if clause.statements:
        _emit_body(writer, clause.statements, depth=depth + 1)


def _format_selector(writer: FormatWriter, sel: Any) -> str:
    if not isinstance(sel, dict):
        return _format_expr_value(writer, sel)
    sel_type = str(sel.get("type") or "")
    if sel_type == "Any":
        return writer.kw("ANY")
    if sel_type == "Range":
        start = _format_range_bound(writer, str(sel.get("start") or ""), sel, "start")
        end = _format_range_bound(writer, str(sel.get("end") or ""), sel, "end")
        return f"{start} {writer.kw('THRU')} {end}"
    if sel_type == "Condition":
        return writer.expr(str(sel.get("text") or ""))
    value = str(sel.get("value") or "")
    if sel.get("quoted"):
        return writer.quote_literal(value)
    if sel.get("figurative") or value.upper() in ("TRUE", "FALSE"):
        return writer.kw(value)
    return writer.literal_or_ident(value)


def _format_range_bound(
    writer: FormatWriter, value: str, sel: dict[str, Any], prefix: str
) -> str:
    if sel.get(f"{prefix}_quoted"):
        return writer.quote_literal(value)
    return writer.literal_or_ident(value)


def _fmt_perform(
    writer: FormatWriter, stmt: PerformStatement, depth: int, top_level: bool
) -> None:
    dot = "." if top_level else ""
    parts = [writer.kw("PERFORM")]
    if stmt.target_paragraph:
        parts.append(writer.ident(stmt.target_paragraph))
        if stmt.thru_paragraph:
            parts.append(f"{writer.kw('THRU')} {writer.ident(stmt.thru_paragraph)}")
    parts.extend(_format_perform_clauses(writer, stmt))
    header = " ".join(parts)

    if stmt.inline_statements or not stmt.target_paragraph:
        writer.emit_area_b(header, depth=depth)
        _emit_body(writer, stmt.inline_statements, depth=depth + 1)
        writer.emit_area_b(f"{writer.kw('END-PERFORM')}{dot}", depth=depth)
    else:
        writer.emit_area_b(f"{header}{dot}", depth=depth)


def _format_perform_clauses(writer: FormatWriter, stmt: PerformStatement) -> list[str]:
    parts: list[str] = []
    if stmt.perform_type == "FOREVER":
        parts.append(writer.kw("FOREVER"))
        return parts
    if stmt.perform_type == "TIMES" and stmt.times_count is not None:
        parts.append(
            f"{writer.literal_or_ident(str(stmt.times_count))} {writer.kw('TIMES')}"
        )
        return parts

    if stmt.test_timing and stmt.test_timing.upper() == "AFTER":
        parts.append(writer.kw("WITH TEST AFTER"))

    if stmt.varying_clause:
        parts.append(
            _format_varying_clause(
                writer, "VARYING", stmt.varying_clause, stmt.until_condition
            )
        )
        for after in stmt.after_clauses:
            parts.append(
                _format_varying_clause(
                    writer, "AFTER", after, after.get("until_condition")
                )
            )
    elif stmt.until_condition is not None:
        parts.append(
            f"{writer.kw('UNTIL')} {_format_condition(writer, stmt.until_condition)}"
        )
    return parts


def _format_varying_clause(
    writer: FormatWriter,
    keyword: str,
    clause: dict[str, Any],
    until_cond: CobolExpression | None,
) -> str:
    parts = [
        writer.kw(keyword),
        writer.literal_or_ident(str(clause.get("variable") or "")),
    ]
    if clause.get("from_value") is not None:
        parts.append(
            f"{writer.kw('FROM')} {writer.literal_or_ident(str(clause['from_value']))}"
        )
    if clause.get("by_value") is not None:
        parts.append(
            f"{writer.kw('BY')} {writer.literal_or_ident(str(clause['by_value']))}"
        )
    if until_cond is not None:
        parts.append(f"{writer.kw('UNTIL')} {_format_condition(writer, until_cond)}")
    return " ".join(parts)


def _fmt_search(
    writer: FormatWriter, stmt: SearchStatement, depth: int, top_level: bool
) -> None:
    dot = "." if top_level else ""
    parts = [writer.kw("SEARCH")]
    if stmt.get_metadata("is_search_all"):
        parts.append(writer.kw("ALL"))
    if stmt.table_name:
        parts.append(writer.ident(stmt.table_name))
    if stmt.varying_variable:
        parts.append(f"{writer.kw('VARYING')} {writer.ident(stmt.varying_variable)}")
    writer.emit_area_b(" ".join(parts), depth=depth)

    at_end = getattr(stmt, ClauseAttr.AT_END, None)
    if at_end:
        writer.emit_area_b(writer.kw("AT END"), depth=depth + 1)
        _emit_body(writer, at_end, depth=depth + 2)
    for clause in stmt.when_clauses:
        cond = writer.expr(str(clause.get("condition") or ""))
        writer.emit_area_b(f"{writer.kw('WHEN')} {cond}".strip(), depth=depth + 1)
        _emit_body(writer, clause.get("statements") or [], depth=depth + 2)
    writer.emit_area_b(f"{writer.kw('END-SEARCH')}{dot}", depth=depth)


def _fmt_goto(
    writer: FormatWriter, stmt: GoStatement, depth: int, top_level: bool
) -> None:
    dot = "." if top_level else ""
    targets = stmt.target_paragraphs or (
        [stmt.target_paragraph] if stmt.target_paragraph else []
    )
    text = f"{writer.kw('GO TO')} {' '.join(writer.ident(t) for t in targets)}".strip()
    if stmt.depending_on_variable:
        text += (
            f" {writer.kw('DEPENDING ON')} "
            f"{writer.literal_or_ident(stmt.depending_on_variable)}"
        )
    writer.emit_area_b(f"{text}{dot}", depth=depth)


_STOP_FIGURATIVES: frozenset[str] = frozenset(
    {
        "ZERO",
        "ZEROS",
        "ZEROES",
        "SPACE",
        "SPACES",
        "HIGH-VALUE",
        "HIGH-VALUES",
        "LOW-VALUE",
        "LOW-VALUES",
        "QUOTE",
        "QUOTES",
        "NULL",
        "NULLS",
    }
)
_STOP_NUMBER_RE = re.compile(r"^[+-]?(?:\d+(?:\.\d*)?|\.\d+)$")


def _format_stop_operand(writer: FormatWriter, stmt: StopStatement) -> str:
    raw = stmt.stop_type
    if stmt.get_metadata("stop_literal_kind") == "string":
        return writer.quote_literal(raw)
    if _STOP_NUMBER_RE.match(raw):
        return writer._format_number(raw)
    if raw.upper() in _STOP_FIGURATIVES:
        return writer.kw(raw)
    return writer.quote_literal(raw)


def _fmt_stop(
    writer: FormatWriter, stmt: StopStatement, depth: int, top_level: bool
) -> None:
    dot = "." if top_level else ""
    if stmt.stop_type == "RUN":
        text = writer.kw("STOP RUN")
        if stmt.returning:
            text += (
                f" {writer.kw('RETURNING')} {writer.literal_or_ident(stmt.returning)}"
            )
    else:
        text = f"{writer.kw('STOP')} {_format_stop_operand(writer, stmt)}"
    writer.emit_area_b(f"{text}{dot}", depth=depth)


def _fmt_exit(
    writer: FormatWriter, stmt: ExitStatement, depth: int, top_level: bool
) -> None:
    dot = "." if top_level else ""
    if stmt.exit_type:
        text = f"{writer.kw('EXIT')} {writer.kw(stmt.exit_type)}"
    else:
        text = writer.kw("EXIT")
    writer.emit_area_b(f"{text}{dot}", depth=depth)


def _fmt_goback(
    writer: FormatWriter, stmt: GobackStatement, depth: int, top_level: bool
) -> None:
    dot = "." if top_level else ""
    text = writer.kw("GOBACK")
    if stmt.returning_value:
        text += (
            f" {writer.kw('RETURNING')} {writer.literal_or_ident(stmt.returning_value)}"
        )
    writer.emit_area_b(f"{text}{dot}", depth=depth)


def _fmt_continue(
    writer: FormatWriter, stmt: ContinueStatement, depth: int, top_level: bool
) -> None:
    dot = "." if top_level else ""
    text = writer.kw("CONTINUE")
    if stmt.delay_expression:
        text += (
            f" {writer.kw('AFTER')} {writer.expr(stmt.delay_expression)} "
            f"{writer.kw('SECONDS')}"
        )
    writer.emit_area_b(f"{text}{dot}", depth=depth)


# ---------------------------------------------------------------------------
# Statement formatters — CALL / ENTRY / INVOKE
# ---------------------------------------------------------------------------


def _format_using_params(
    writer: FormatWriter, params: list[CallParameter]
) -> list[str]:
    if not params:
        return []
    parts = [writer.kw("USING")]
    last_mode = "REFERENCE"
    for param in params:
        mode = (param.passing_mode or "REFERENCE").upper()
        if mode != last_mode:
            parts.append(f"{writer.kw('BY')} {writer.kw(mode)}")
            last_mode = mode
        parts.append(writer.literal_or_ident(param.name))
    return parts


def _fmt_call(
    writer: FormatWriter, stmt: CallStatement, depth: int, top_level: bool
) -> None:
    if stmt.is_dynamic:
        ref = stmt.get_metadata("called_program_reference")
        rendered_callee = (
            writer.expr(str(ref)) if ref else writer.ident(stmt.called_program or "")
        )
    else:
        rendered_callee = writer.quote_literal(stmt.called_program or "")
    parts = [writer.kw("CALL"), rendered_callee]
    parts.extend(_format_using_params(writer, stmt.using_parameters))
    if stmt.giving_parameter:
        parts.append(f"{writer.kw('GIVING')} {writer.ident(stmt.giving_parameter)}")
    if stmt.returning_parameter:
        parts.append(
            f"{writer.kw('RETURNING')} {writer.ident(stmt.returning_parameter)}"
        )
    _emit_with_handlers(writer, stmt, " ".join(parts), depth, top_level)


def _fmt_entry(
    writer: FormatWriter, stmt: EntryStatement, depth: int, top_level: bool
) -> None:
    dot = "." if top_level else ""
    parts = [writer.kw("ENTRY"), writer.quote_literal(stmt.entry_name or "")]
    if stmt.using_parameters:
        params = [
            CallParameter(
                name,
                stmt.parameter_modes[i]
                if i < len(stmt.parameter_modes)
                else "REFERENCE",
            )
            for i, name in enumerate(stmt.using_parameters)
        ]
        parts.extend(_format_using_params(writer, params))
    writer.emit_area_b(" ".join(parts) + dot, depth=depth)


# ---------------------------------------------------------------------------
# Statement formatters — I/O
# ---------------------------------------------------------------------------


def _fmt_open(
    writer: FormatWriter, stmt: IOOpenStatement, depth: int, top_level: bool
) -> None:
    dot = "." if top_level else ""
    parts = [writer.kw("OPEN")]
    last_mode: str | None = None
    for fname in stmt.file_names:
        mode = (stmt.file_modes.get(fname) or stmt.open_mode or "INPUT").upper()
        if mode != last_mode:
            parts.append(writer.kw(mode))
            last_mode = mode
        parts.append(writer.ident(fname))
    if stmt.reversed_mode:
        parts.append(writer.kw("REVERSED"))
    if stmt.no_rewind:
        parts.append(writer.kw("WITH NO REWIND"))
    if stmt.with_lock:
        parts.append(writer.kw("WITH LOCK"))
    if stmt.with_reposition:
        parts.append(writer.kw("REPOSITION"))
    writer.emit_area_b(" ".join(parts) + dot, depth=depth)


def _fmt_close(
    writer: FormatWriter, stmt: IOCloseStatement, depth: int, top_level: bool
) -> None:
    dot = "." if top_level else ""
    parts = [writer.kw("CLOSE")]
    for fname in stmt.file_names:
        parts.append(writer.ident(fname))
        opts = stmt.close_options.get(fname) or {}
        if opts.get("reel"):
            parts.append(writer.kw("REEL"))
        elif opts.get("unit"):
            parts.append(writer.kw("UNIT"))
        if opts.get("for_removal"):
            parts.append(writer.kw("FOR REMOVAL"))
        if opts.get("no_rewind"):
            parts.append(writer.kw("WITH NO REWIND"))
        if opts.get("with_lock"):
            parts.append(writer.kw("WITH LOCK"))
    writer.emit_area_b(" ".join(parts) + dot, depth=depth)


def _fmt_read(
    writer: FormatWriter, stmt: IOReadStatement, depth: int, top_level: bool
) -> None:
    parts = [writer.kw("READ"), writer.ident(stmt.file_name or "")]
    if stmt.access_mode:
        parts.append(writer.kw(stmt.access_mode))
    parts.append(writer.kw("RECORD"))
    if stmt.into_target:
        parts.append(f"{writer.kw('INTO')} {writer.literal_or_ident(stmt.into_target)}")
    if stmt.with_lock:
        parts.append(writer.kw("WITH LOCK"))
    if stmt.with_nowait:
        parts.append(writer.kw("WITH NO WAIT"))
    if stmt.key_name:
        parts.append(f"{writer.kw('KEY IS')} {writer.literal_or_ident(stmt.key_name)}")
    _emit_with_handlers(writer, stmt, " ".join(parts), depth, top_level)


def _fmt_write(
    writer: FormatWriter, stmt: IOWriteStatement, depth: int, top_level: bool
) -> None:
    target = stmt.record_name or stmt.file_name or ""
    parts = [writer.kw("WRITE"), writer.ident(target)]
    if stmt.from_clause:
        parts.append(f"{writer.kw('FROM')} {writer.literal_or_ident(stmt.from_clause)}")
    if stmt.advancing_clause:
        parts.append(_format_advancing(writer, stmt.advancing_clause))
    _emit_with_handlers(writer, stmt, " ".join(parts), depth, top_level)


def _format_advancing(writer: FormatWriter, adv: dict[str, Any]) -> str:
    mode = writer.kw(str(adv.get("type") or "AFTER"))
    val = adv.get("value")
    unit = str(adv.get("unit") or "").upper()
    if unit == "CHANNEL" or str(val).upper() == "PAGE":
        return f"{mode} {writer.kw('ADVANCING PAGE')}"
    if unit == "MNEMONIC" and val is not None:
        return f"{mode} {writer.kw('ADVANCING')} {writer.ident(str(val))}"
    if val is not None:
        return (
            f"{mode} {writer.kw('ADVANCING')} "
            f"{writer.literal_or_ident(str(val))} {writer.kw('LINES')}"
        )
    return f"{mode} {writer.kw('ADVANCING')}"


def _fmt_rewrite(
    writer: FormatWriter, stmt: IORewriteStatement, depth: int, top_level: bool
) -> None:
    target = stmt.record_name or stmt.file_name or ""
    parts = [writer.kw("REWRITE"), writer.ident(target)]
    if stmt.from_clause:
        parts.append(f"{writer.kw('FROM')} {writer.literal_or_ident(stmt.from_clause)}")
    _emit_with_handlers(writer, stmt, " ".join(parts), depth, top_level)


def _fmt_delete(
    writer: FormatWriter, stmt: IODeleteStatement, depth: int, top_level: bool
) -> None:
    header = (
        f"{writer.kw('DELETE')} {writer.ident(stmt.file_name or '')} "
        f"{writer.kw('RECORD')}"
    )
    _emit_with_handlers(writer, stmt, header, depth, top_level)


def _fmt_start(
    writer: FormatWriter, stmt: IOStartStatement, depth: int, top_level: bool
) -> None:
    parts = [writer.kw("START"), writer.ident(stmt.file_name or "")]
    if stmt.key_name:
        cond = writer.kw(stmt.key_condition or "EQUAL")
        parts.append(
            f"{writer.kw('KEY IS')} {cond} {writer.literal_or_ident(stmt.key_name)}"
        )
    _emit_with_handlers(writer, stmt, " ".join(parts), depth, top_level)


def _fmt_unlock(
    writer: FormatWriter, stmt: IOUnlockStatement, depth: int, top_level: bool
) -> None:
    dot = "." if top_level else ""
    parts = [writer.kw("UNLOCK"), writer.ident(stmt.file_name or "")]
    if stmt.record_scope:
        parts.append(writer.kw(stmt.record_scope))
    writer.emit_area_b(" ".join(parts) + dot, depth=depth)


_SCREEN_PHRASE_KEYWORDS: frozenset[str] = frozenset(
    {
        "AT",
        "AUTO",
        "AUTO-SKIP",
        "BACKGROUND-COLOR",
        "BEEP",
        "BELL",
        "BLANK",
        "BLINK",
        "COL",
        "COLUMN",
        "EOL",
        "EOS",
        "ERASE",
        "FOREGROUND-COLOR",
        "FULL",
        "HIGHLIGHT",
        "IS",
        "LINE",
        "LOWLIGHT",
        "NO-ECHO",
        "PROMPT",
        "REQUIRED",
        "REVERSE-VIDEO",
        "SCREEN",
        "SECURE",
        "UNDERLINE",
        "WITH",
    }
)


def _format_screen_phrase(writer: FormatWriter, phrase: str) -> str:
    styled: list[str] = []
    for tok in phrase.split():
        if tok.upper() in _SCREEN_PHRASE_KEYWORDS:
            styled.append(writer.kw(tok))
        else:
            styled.append(writer.literal_or_ident(tok))
    return " ".join(styled)


def _group_display_position_phrases(phrases: list[str]) -> list[list[str]] | None:
    """Group purely positional screen phrases into one group per DISPLAY item."""
    groups: list[list[str]] = []
    for phrase in phrases:
        words = phrase.upper().split()
        if not words:
            return None
        first = words[0]
        second = words[1] if len(words) > 1 else ""
        if first == "AT":
            groups.append([phrase])
        elif first == "LINE":
            groups.append([phrase])
        elif first in ("COLUMN", "COL"):
            if groups and groups[-1][-1].upper().startswith(("AT LINE", "LINE")):
                groups[-1].append(phrase)
            else:
                groups.append([phrase])
        else:
            return None
        if first == "AT" and second == "LINE" and len(words) < 3:
            return None
    return groups


def _fmt_display(
    writer: FormatWriter, stmt: DisplayStatement, depth: int, top_level: bool
) -> None:
    dot = "." if top_level else ""
    parts = [writer.kw("DISPLAY")]
    pos_groups = (
        _group_display_position_phrases(stmt.screen_phrases)
        if len(stmt.display_items) > 1 and stmt.screen_phrases
        else None
    )
    if pos_groups is not None and len(pos_groups) == len(stmt.display_items):
        for item, grp in zip(stmt.display_items, pos_groups, strict=True):
            parts.append(writer.literal_or_ident(item))
            parts.extend(_format_screen_phrase(writer, p) for p in grp)
        if stmt.output_device:
            parts.append(
                f"{writer.kw('UPON')} {writer.literal_or_ident(stmt.output_device)}"
            )
    else:
        parts.extend(writer.literal_or_ident(item) for item in stmt.display_items)
        _append_display_clauses(writer, stmt, parts)
    if stmt.with_no_advancing:
        parts.append(writer.kw("WITH NO ADVANCING"))
    writer.emit_area_b(" ".join(parts) + dot, depth=depth)


def _append_display_clauses(
    writer: FormatWriter, stmt: DisplayStatement, parts: list[str]
) -> None:
    if stmt.output_device:
        parts.append(
            f"{writer.kw('UPON')} {writer.literal_or_ident(stmt.output_device)}"
        )
    phrase_upper = " ".join(stmt.screen_phrases).upper()
    if (
        stmt.at_line is not None
        and "LINE" not in phrase_upper
        and "AT " not in phrase_upper
    ):
        parts.append(f"{writer.kw('AT LINE')} {stmt.at_line}")
    if (
        stmt.at_column is not None
        and "COLUMN" not in phrase_upper
        and "COL " not in phrase_upper
        and "AT " not in phrase_upper
    ):
        parts.append(f"{writer.kw('COLUMN')} {stmt.at_column}")
    if stmt.screen_phrases:
        parts.extend(_format_screen_phrase(writer, p) for p in stmt.screen_phrases)


def _fmt_accept(
    writer: FormatWriter, stmt: IOAcceptStatement, depth: int, top_level: bool
) -> None:
    parts = [writer.kw("ACCEPT"), writer.literal_or_ident(stmt.target or "")]
    if stmt.from_source:
        parts.append(f"{writer.kw('FROM')} {writer.literal_or_ident(stmt.from_source)}")
        if stmt.environment_name:
            parts.append(writer.literal_or_ident(stmt.environment_name))
    if (
        stmt.at_line is not None
        and stmt.at_column is not None
        and 0 <= stmt.at_line <= 99
        and 0 <= stmt.at_column <= 99
    ):
        parts.append(f"{writer.kw('AT')} {stmt.at_line:02d}{stmt.at_column:02d}")
    else:
        if stmt.at_line is not None:
            parts.append(f"{writer.kw('AT LINE')} {stmt.at_line}")
        if stmt.at_column is not None:
            parts.append(f"{writer.kw('COLUMN')} {stmt.at_column}")
    _append_accept_flags(writer, stmt, parts)
    _emit_with_handlers(writer, stmt, " ".join(parts), depth, top_level)


def _append_accept_flags(
    writer: FormatWriter, stmt: IOAcceptStatement, parts: list[str]
) -> None:
    if stmt.with_no_echo:
        parts.append(writer.kw("WITH NO-ECHO"))
    if stmt.secure:
        parts.append(writer.kw("SECURE"))
    if stmt.with_beep:
        parts.append(writer.kw("BEEP"))
    if stmt.auto_skip:
        parts.append(writer.kw("AUTO-SKIP"))
    if stmt.upper:
        parts.append(writer.kw("UPPER"))
    if stmt.timeout_value is not None:
        parts.append(f"{writer.kw('TIMEOUT')} {stmt.timeout_value}")


# ---------------------------------------------------------------------------
# Statement formatters — String, Inspect, Set, Initialize, Sort/Merge
# ---------------------------------------------------------------------------


def _fmt_string(
    writer: FormatWriter, stmt: StringStatement, depth: int, top_level: bool
) -> None:
    parts = [writer.kw("STRING")]
    if stmt.groups:
        for grp in stmt.groups:
            parts.extend(writer.literal_or_ident(s) for s in grp.get("sources") or [])
            delim = grp.get("delimiter")
            if delim:
                parts.append(
                    f"{writer.kw('DELIMITED BY')} {writer.literal_or_ident(str(delim))}"
                )
    else:
        parts.extend(writer.literal_or_ident(o) for o in stmt.operands)
        if stmt.delimiters:
            parts.append(
                f"{writer.kw('DELIMITED BY')} "
                f"{writer.literal_or_ident(stmt.delimiters[0])}"
            )
    if stmt.into_target:
        parts.append(f"{writer.kw('INTO')} {writer.literal_or_ident(stmt.into_target)}")
    if stmt.pointer_variable:
        parts.append(
            f"{writer.kw('WITH POINTER')} "
            f"{writer.literal_or_ident(stmt.pointer_variable)}"
        )
    _emit_with_handlers(writer, stmt, " ".join(parts), depth, top_level)


def _fmt_unstring(
    writer: FormatWriter, stmt: UnstringStatement, depth: int, top_level: bool
) -> None:
    parts = [writer.kw("UNSTRING"), writer.literal_or_ident(stmt.source_operand or "")]
    if stmt.delimiters:
        delim_parts: list[str] = []
        for idx, delim in enumerate(stmt.delimiters):
            is_all = idx < len(stmt.delimiter_all) and stmt.delimiter_all[idx]
            prefix = f"{writer.kw('ALL')} " if is_all else ""
            delim_parts.append(f"{prefix}{writer.literal_or_ident(delim)}")
        joiner = f" {writer.kw('OR')} "
        parts.append(f"{writer.kw('DELIMITED BY')} {joiner.join(delim_parts)}")
    if stmt.into_targets:
        parts.append(writer.kw("INTO"))
        for info in stmt.into_targets:
            parts.append(writer.literal_or_ident(str(info.get("target") or "")))
            if info.get("delimiter_var"):
                parts.append(
                    f"{writer.kw('DELIMITER IN')} "
                    f"{writer.literal_or_ident(str(info['delimiter_var']))}"
                )
            if info.get("count_var"):
                parts.append(
                    f"{writer.kw('COUNT IN')} "
                    f"{writer.literal_or_ident(str(info['count_var']))}"
                )
    if stmt.pointer_variable:
        parts.append(
            f"{writer.kw('WITH POINTER')} "
            f"{writer.literal_or_ident(stmt.pointer_variable)}"
        )
    if stmt.tallying_variable:
        parts.append(
            f"{writer.kw('TALLYING IN')} "
            f"{writer.literal_or_ident(stmt.tallying_variable)}"
        )
    _emit_with_handlers(writer, stmt, " ".join(parts), depth, top_level)


def _fmt_inspect(
    writer: FormatWriter, stmt: InspectStatement, depth: int, top_level: bool
) -> None:
    dot = "." if top_level else ""
    parts = [writer.kw("INSPECT"), writer.literal_or_ident(stmt.target or "")]
    if stmt.tallying_clauses:
        parts.append(writer.kw("TALLYING"))
        for clause in stmt.tallying_clauses:
            parts.append(_format_inspect_tallying(writer, clause))
    if stmt.replacing_clauses:
        parts.append(writer.kw("REPLACING"))
        for clause in stmt.replacing_clauses:
            parts.append(_format_inspect_replacing(writer, clause))
    if stmt.converting_from is not None and stmt.converting_to is not None:
        conv = (
            f"{writer.kw('CONVERTING')} {writer.literal_or_ident(stmt.converting_from)} "
            f"{writer.kw('TO')} {writer.literal_or_ident(stmt.converting_to)}"
        )
        conv += _format_before_after(
            writer, stmt.converting_before, stmt.converting_after
        )
        parts.append(conv)
    writer.emit_area_b(" ".join(p for p in parts if p) + dot, depth=depth)


def _format_inspect_tallying(writer: FormatWriter, clause: dict[str, Any]) -> str:
    val = clause.get("value")
    if isinstance(val, str) and val.upper() == "END-INSPECT":
        return ""
    counter = writer.literal_or_ident(str(clause.get("counter") or ""))
    for_type = str(clause.get("for_type") or "ALL").upper()
    head = f"{counter} {writer.kw('FOR')} {writer.kw(for_type)}"
    if val is not None and for_type != "CHARACTERS":
        head += f" {writer.literal_or_ident(str(val))}"
    return head + _format_before_after(
        writer, clause.get("before"), clause.get("after")
    )


def _format_inspect_replacing(writer: FormatWriter, clause: dict[str, Any]) -> str:
    rep_type = str(clause.get("replace_type") or "ALL").upper()
    from_val = clause.get("from_value")
    to_val = writer.literal_or_ident(str(clause.get("to_value") or ""))
    if rep_type == "CHARACTERS":
        head = f"{writer.kw('CHARACTERS BY')} {to_val}"
    else:
        head = (
            f"{writer.kw(rep_type)} {writer.literal_or_ident(str(from_val or ''))} "
            f"{writer.kw('BY')} {to_val}"
        )
    return head + _format_before_after(
        writer, clause.get("before"), clause.get("after")
    )


def _format_before_after(writer: FormatWriter, before: Any, after: Any) -> str:
    extra = ""
    if before:
        extra += (
            f" {writer.kw('BEFORE INITIAL')} {writer.literal_or_ident(str(before))}"
        )
    if after:
        extra += f" {writer.kw('AFTER INITIAL')} {writer.literal_or_ident(str(after))}"
    return extra


def _fmt_set(
    writer: FormatWriter, stmt: SetStatement, depth: int, top_level: bool
) -> None:
    dot = "." if top_level else ""
    parts = [writer.kw("SET")]
    parts.append(
        _format_set_group(
            writer,
            stmt.targets,
            stmt.set_type,
            stmt.value,
            targets_addr=stmt.targets_are_address_of,
            val_addr=stmt.value_is_address_of,
            val_entry=bool(stmt.get_metadata("value_is_entry")),
        )
    )
    for grp in stmt.groups:
        parts.append(
            _format_set_group(
                writer,
                grp.get("targets") or [],
                grp.get("set_type"),
                grp.get("value"),
                targets_addr=False,
                val_addr=bool(grp.get("value_is_address_of")),
                val_entry=bool(grp.get("value_is_entry")),
            )
        )
    writer.emit_area_b(" ".join(p for p in parts if p) + dot, depth=depth)


def _format_set_group(
    writer: FormatWriter,
    targets: list[str],
    set_type: str | None,
    value: str | None,
    *,
    targets_addr: bool,
    val_addr: bool,
    val_entry: bool,
) -> str:
    t_prefix = f"{writer.kw('ADDRESS OF')} " if targets_addr else ""
    target_str = " ".join(f"{t_prefix}{writer.literal_or_ident(t)}" for t in targets)
    kind = (set_type or "TO").upper()
    if kind in ("TRUE", "FALSE"):
        return f"{target_str} {writer.kw('TO')} {writer.kw(kind)}"
    if kind in ("UP_BY", "DOWN_BY"):
        direction = "UP BY" if kind == "UP_BY" else "DOWN BY"
        return (
            f"{target_str} {writer.kw(direction)} "
            f"{writer.literal_or_ident(value or '')}"
        )
    v_prefix = ""
    if val_addr:
        v_prefix = f"{writer.kw('ADDRESS OF')} "
    elif val_entry:
        v_prefix = f"{writer.kw('ENTRY')} "
    val_str = writer.literal_or_ident(value or "") if value is not None else ""
    return f"{target_str} {writer.kw('TO')} {v_prefix}{val_str}".strip()


def _fmt_initialize(
    writer: FormatWriter, stmt: InitializeStatement, depth: int, top_level: bool
) -> None:
    dot = "." if top_level else ""
    parts = [writer.kw("INITIALIZE")]
    parts.extend(writer.literal_or_ident(t) for t in stmt.targets)
    if stmt.with_filler:
        parts.append(writer.kw("WITH FILLER"))
    if stmt.to_value_category:
        parts.append(f"{writer.kw(stmt.to_value_category)} {writer.kw('TO VALUE')}")
    if stmt.replacing_clauses:
        parts.append(writer.kw("REPLACING"))
        for rep in stmt.replacing_clauses:
            cat = writer.kw(str(rep.get("category") or "ALPHANUMERIC"))
            by_val = writer.literal_or_ident(str(rep.get("by_value") or ""))
            parts.append(f"{cat} {writer.kw('DATA BY')} {by_val}")
    if stmt.to_default:
        parts.append(writer.kw("THEN TO DEFAULT"))
    writer.emit_area_b(" ".join(parts) + dot, depth=depth)


def _fmt_sort_merge(
    writer: FormatWriter,
    stmt: SortStatement | MergeStatement,
    depth: int,
    top_level: bool,
) -> None:
    dot = "." if top_level else ""
    verb = "SORT" if isinstance(stmt, SortStatement) else "MERGE"
    parts = [writer.kw(verb), writer.ident(stmt.file_name or "")]
    for key in stmt.keys:
        order = writer.kw(str(key.get("order") or "ASCENDING"))
        field = writer.ident(str(key.get("field") or ""))
        parts.append(f"{writer.kw('ON')} {order} {writer.kw('KEY')} {field}")
    if isinstance(stmt, SortStatement) and stmt.duplicates_in_order:
        parts.append(writer.kw("WITH DUPLICATES IN ORDER"))
    if stmt.collating_sequence:
        parts.append(
            f"{writer.kw('COLLATING SEQUENCE IS')} "
            f"{writer.ident(stmt.collating_sequence)}"
        )
    _append_sort_merge_io(writer, stmt, parts)
    writer.emit_area_b(" ".join(parts) + dot, depth=depth)


def _append_sort_merge_io(
    writer: FormatWriter,
    stmt: SortStatement | MergeStatement,
    parts: list[str],
) -> None:
    if isinstance(stmt, SortStatement) and stmt.input_procedure:
        ip = f"{writer.kw('INPUT PROCEDURE IS')} {writer.ident(stmt.input_procedure)}"
        if stmt.input_procedure_thru:
            ip += f" {writer.kw('THRU')} {writer.ident(stmt.input_procedure_thru)}"
        parts.append(ip)
    elif stmt.using_files:
        files = " ".join(writer.ident(f) for f in stmt.using_files)
        parts.append(f"{writer.kw('USING')} {files}")

    if stmt.output_procedure:
        op = f"{writer.kw('OUTPUT PROCEDURE IS')} {writer.ident(stmt.output_procedure)}"
        if stmt.output_procedure_thru:
            op += f" {writer.kw('THRU')} {writer.ident(stmt.output_procedure_thru)}"
        parts.append(op)
    elif stmt.giving_files:
        files = " ".join(writer.ident(f) for f in stmt.giving_files)
        parts.append(f"{writer.kw('GIVING')} {files}")


def _fmt_release(
    writer: FormatWriter, stmt: ReleaseStatement, depth: int, top_level: bool
) -> None:
    dot = "." if top_level else ""
    parts = [writer.kw("RELEASE"), writer.ident(stmt.record_name or "")]
    if stmt.from_source:
        parts.append(f"{writer.kw('FROM')} {writer.literal_or_ident(stmt.from_source)}")
    writer.emit_area_b(" ".join(parts) + dot, depth=depth)


def _fmt_return(
    writer: FormatWriter, stmt: ReturnStatement, depth: int, top_level: bool
) -> None:
    parts = [
        writer.kw("RETURN"),
        writer.ident(stmt.file_name or ""),
        writer.kw("RECORD"),
    ]
    if stmt.into_target:
        parts.append(f"{writer.kw('INTO')} {writer.literal_or_ident(stmt.into_target)}")
    _emit_with_handlers(writer, stmt, " ".join(parts), depth, top_level)


# ---------------------------------------------------------------------------
# Statement formatters — EXEC SQL / CICS / IMS & Misc
# ---------------------------------------------------------------------------


def _fmt_exec_sql(
    writer: FormatWriter, stmt: ExecSQLStatement, depth: int, top_level: bool
) -> None:
    dot = "." if top_level else ""
    iface = str(stmt.get_metadata("interface") or "SQL").upper()
    writer.emit_area_b(f"{writer.kw('EXEC')} {writer.kw(iface)}", depth=depth)
    writer.emit_raw_block_lines(
        split_source_lines(stmt.sql_text or ""), depth=depth + 1
    )
    writer.emit_area_b(f"{writer.kw('END-EXEC')}{dot}", depth=depth)


def _fmt_exec_cics(
    writer: FormatWriter, stmt: ExecCicsStatement, depth: int, top_level: bool
) -> None:
    dot = "." if top_level else ""
    cmd = writer.kw(stmt.cics_command) if stmt.cics_command else ""
    head = f"{writer.kw('EXEC CICS')} {cmd}".strip()
    writer.emit_area_b(head, depth=depth)
    quoted = stmt.get_metadata("quoted_cics_text")
    cics_body = quoted if isinstance(quoted, str) else (stmt.cics_text or "")
    writer.emit_raw_block_lines(split_source_lines(cics_body), depth=depth + 1)
    writer.emit_area_b(f"{writer.kw('END-EXEC')}{dot}", depth=depth)


def _fmt_exec_ims(
    writer: FormatWriter, stmt: ExecImsStatement, depth: int, top_level: bool
) -> None:
    dot = "." if top_level else ""
    cmd = writer.kw(stmt.ims_command) if stmt.ims_command else ""
    head = f"{writer.kw('EXEC DLI')} {cmd}".strip()
    quoted = stmt.get_metadata("quoted_ims_text")
    ims_body = quoted if isinstance(quoted, str) else (stmt.ims_text or "")
    body_lines = [ln.strip() for ln in split_source_lines(ims_body) if ln.strip()]
    if body_lines:
        writer.emit_area_b(f"{head} {body_lines[0]}", depth=depth)
        writer.emit_raw_block_lines(body_lines[1:], depth=depth + 1)
    else:
        writer.emit_area_b(head, depth=depth)
    writer.emit_area_b(f"{writer.kw('END-EXEC')}{dot}", depth=depth)


def _fmt_use(
    writer: FormatWriter, stmt: UseStatement, depth: int, top_level: bool
) -> None:
    dot = "." if top_level else ""
    parts = [writer.kw("USE")]
    if stmt.is_global:
        parts.append(writer.kw("GLOBAL"))
    use_type = (stmt.use_type or "ERROR").upper()
    if use_type == "REPORTING":
        groups = " ".join(writer.ident(g) for g in stmt.report_groups)
        parts.append(f"{writer.kw('BEFORE REPORTING')} {groups}".strip())
    elif use_type == "DEBUGGING":
        names = " ".join(writer.ident(f) for f in stmt.file_names)
        parts.append(f"{writer.kw('FOR DEBUGGING ON')} {names}".strip())
    else:
        names = " ".join(writer.literal_or_ident(f) for f in stmt.file_names)
        parts.append(
            f"{writer.kw('AFTER STANDARD')} {writer.kw(use_type)} "
            f"{writer.kw('PROCEDURE ON')} {names}".strip()
        )
    writer.emit_area_b(" ".join(parts) + dot, depth=depth)


def _fmt_cancel(
    writer: FormatWriter, stmt: CancelStatement, depth: int, top_level: bool
) -> None:
    dot = "." if top_level else ""
    items: list[str] = []
    for idx, name in enumerate(stmt.program_names):
        is_lit = (
            idx < len(stmt.program_names_literal) and stmt.program_names_literal[idx]
        )
        items.append(writer.quote_literal(name) if is_lit else writer.ident(name))
    writer.emit_area_b(
        f"{writer.kw('CANCEL')} {' '.join(items)}{dot}".strip(), depth=depth
    )


def _fmt_alter(
    writer: FormatWriter, stmt: AlterStatement, depth: int, top_level: bool
) -> None:
    dot = "." if top_level else ""
    chunks: list[str] = []
    for alt in stmt.alterations:
        src = writer.ident(alt["from_paragraph"])
        if alt.get("from_qualifier"):
            src += f" {writer.kw('OF')} {writer.ident(alt['from_qualifier'])}"
        dst = writer.ident(alt["to_paragraph"])
        if alt.get("to_qualifier"):
            dst += f" {writer.kw('OF')} {writer.ident(alt['to_qualifier'])}"
        chunks.append(f"{src} {writer.kw('TO PROCEED TO')} {dst}")
    writer.emit_area_b(f"{writer.kw('ALTER')} {' '.join(chunks)}{dot}", depth=depth)


_XML_JSON_KEYWORDS: frozenset[str] = frozenset(
    {
        "ALL",
        "AND",
        "ATTRIBUTE",
        "ATTRIBUTES",
        "BOOLEAN",
        "BY",
        "CONTENT",
        "CONVERTING",
        "COUNT",
        "DECIMAL",
        "DETAIL",
        "ELEMENT",
        "ENCODING",
        "EVERY",
        "FALSE",
        "FILE",
        "FROM",
        "HIGH-VALUE",
        "HIGH-VALUES",
        "IN",
        "INTO",
        "IS",
        "JSON",
        "LOW-VALUE",
        "LOW-VALUES",
        "NAME",
        "NAMESPACE",
        "NAMESPACE-PREFIX",
        "NATIONAL",
        "NONNUMERIC",
        "NUMERIC",
        "OF",
        "OMITTED",
        "PROCEDURE",
        "PROCESSING",
        "RETURNING",
        "SPACE",
        "SPACES",
        "SUPPRESS",
        "THROUGH",
        "THRU",
        "TO",
        "TRUE",
        "TYPE",
        "USING",
        "VALIDATING",
        "WHEN",
        "WITH",
        "XML-DECLARATION",
        "ZERO",
        "ZEROES",
        "ZEROS",
    }
)

_XML_JSON_CLAUSE_STARTS: frozenset[str] = frozenset(
    {
        "ATTRIBUTES",
        "CONVERTING",
        "COUNT",
        "DETAIL",
        "ENCODING",
        "INTO",
        "NAMESPACE",
        "NAMESPACE-PREFIX",
        "PROCEDURE",
        "PROCESSING",
        "RETURNING",
        "SUPPRESS",
        "TYPE",
        "VALIDATING",
        "WITH",
        "XML-DECLARATION",
    }
)

_XML_CLAUSE_TOKEN_RE = re.compile(
    r"""
    [A-Za-z]'(?:''|[^'])*'
    |[A-Za-z]"(?:""|[^"])*"
    |'(?:''|[^'])*'
    |"(?:""|[^"])*"
    |[A-Za-z0-9][A-Za-z0-9_-]*
    |\S
    """,
    re.VERBOSE,
)


def _xml_known_identifiers(stmt: XmlJsonStatement) -> set[str]:
    known: set[str] = set()
    sources: list[str | None] = [
        *stmt.clause_items,
        stmt.count_in,
        stmt.into_item,
        stmt.processing_procedure,
        stmt.processing_procedure_thru,
    ]
    for src in sources:
        if not src:
            continue
        for tok in _XML_CLAUSE_TOKEN_RE.findall(src):
            up = tok.upper()
            if up not in ("OF", "IN", "(", ")", ",", ":"):
                known.add(up)
    return known


def _is_already_quoted(tok: str) -> bool:
    if len(tok) >= 2 and tok[0] in ("'", '"') and tok[-1] == tok[0]:
        return True
    return (
        len(tok) >= 3
        and tok[0].isalpha()
        and tok[1] in ("'", '"')
        and tok[-1] == tok[1]
    )


_XML_MODE_TRIGGERS: dict[str, str] = {
    "NAME": "NAME_ITEM",
    "NAMESPACE": "NS_VAL",
    "NAMESPACE-PREFIX": "NS_VAL",
    "WHEN": "WHEN_VAL",
    "USING": "USING_VAL",
}


def _style_xml_ns_token(
    writer: FormatWriter, tok: str, up: str, known_ids: set[str]
) -> tuple[str, str]:
    if up == "IS":
        return writer.kw(tok), "NS_VAL"
    if up in known_ids:
        return writer.ident(tok), ""
    return writer.quote_literal(tok), ""


def _style_xml_clause_token(
    writer: FormatWriter,
    tok: str,
    mode: str,
    known_ids: set[str],
) -> tuple[str, str]:
    up = tok.upper()
    if _is_already_quoted(tok):
        return tok, ("NAME_ITEM" if mode == "NAME_VAL" else "")
    triggered = _XML_MODE_TRIGGERS.get(up)
    if triggered is not None:
        return writer.kw(tok), triggered
    if mode == "NAME_ITEM":
        return _style_xml_name_item(writer, tok, up)
    if mode == "NAME_VAL":
        styled = writer.kw(tok) if up == "OMITTED" else writer.quote_literal(tok)
        return styled, "NAME_ITEM"
    if mode == "NS_VAL":
        return _style_xml_ns_token(writer, tok, up, known_ids)
    if mode in ("WHEN_VAL", "USING_VAL"):
        return _style_xml_value_token(writer, tok, up, known_ids)
    if up in _XML_JSON_KEYWORDS:
        return writer.kw(tok), ""
    return writer.literal_or_ident(tok), ""


def _style_xml_name_item(writer: FormatWriter, tok: str, up: str) -> tuple[str, str]:
    if up in ("OF", "IN"):
        return writer.kw(tok), "NAME_ITEM"
    if up == "IS":
        return writer.kw(tok), "NAME_VAL"
    if up in _XML_JSON_CLAUSE_STARTS:
        return writer.kw(tok), ""
    return writer.ident(tok), "NAME_ITEM"


def _style_xml_value_token(
    writer: FormatWriter, tok: str, up: str, known_ids: set[str]
) -> tuple[str, str]:
    if up in _XML_JSON_KEYWORDS:
        return writer.kw(tok), ""
    if tok.isdigit():
        return tok, ""
    if up in known_ids:
        return writer.ident(tok), ""
    return writer.quote_literal(tok), ""


def _format_xml_json_clauses(writer: FormatWriter, stmt: XmlJsonStatement) -> str:
    tokens = _XML_CLAUSE_TOKEN_RE.findall(stmt.clause_text or "")
    if not tokens:
        return (stmt.clause_text or "").strip()
    known_ids = _xml_known_identifiers(stmt)
    out: list[str] = []
    mode = ""
    for tok in tokens:
        styled, mode = _style_xml_clause_token(writer, tok, mode, known_ids)
        if out and (tok in (",", ")", ":") or out[-1] in ("(", ":")):
            out[-1] = f"{out[-1]}{styled}"
        else:
            out.append(styled)
    return " ".join(out)


def _fmt_xml_json(
    writer: FormatWriter, stmt: XmlJsonStatement, depth: int, top_level: bool
) -> None:
    parts = [writer.kw(stmt.verb), writer.kw(stmt.action)]
    if stmt.primary_operand:
        parts.append(writer.literal_or_ident(stmt.primary_operand))
    if stmt.from_item:
        parts.append(f"{writer.kw('FROM')} {writer.literal_or_ident(stmt.from_item)}")
    if stmt.clause_text:
        parts.append(_format_xml_json_clauses(writer, stmt))
    end_word = f"END-{stmt.verb.upper()}"
    _emit_with_handlers(
        writer, stmt, " ".join(parts), depth, top_level, end_word=end_word
    )


def _fmt_invoke(
    writer: FormatWriter, stmt: InvokeStatement, depth: int, top_level: bool
) -> None:
    dot = "." if top_level else ""
    method = (
        writer.quote_literal(stmt.method_name or "")
        if stmt.method_is_literal
        else writer.ident(stmt.method_name or "")
    )
    parts = [
        writer.kw("INVOKE"),
        writer.literal_or_ident(stmt.object_name or ""),
        method,
    ]
    parts.extend(_format_using_params(writer, stmt.using_parameters))
    if stmt.returning_target:
        parts.append(
            f"{writer.kw('RETURNING')} {writer.literal_or_ident(stmt.returning_target)}"
        )
    writer.emit_area_b(" ".join(parts) + dot, depth=depth)


def _fmt_allocate(
    writer: FormatWriter, stmt: AllocateStatement, depth: int, top_level: bool
) -> None:
    dot = "." if top_level else ""
    parts = [writer.kw("ALLOCATE")]
    if stmt.is_characters and stmt.size_expr:
        parts.append(
            f"{writer.literal_or_ident(stmt.size_expr)} {writer.kw('CHARACTERS')}"
        )
    elif stmt.data_item:
        parts.append(writer.ident(stmt.data_item))
    if stmt.initialized:
        parts.append(writer.kw("INITIALIZED"))
    if stmt.returning_target:
        parts.append(
            f"{writer.kw('RETURNING')} {writer.literal_or_ident(stmt.returning_target)}"
        )
    writer.emit_area_b(" ".join(parts) + dot, depth=depth)


def _fmt_misc_simple(
    writer: FormatWriter, stmt: CobolStatement, depth: int, top_level: bool
) -> None:
    dot = "." if top_level else ""
    text = _simple_statement_text(writer, stmt)
    writer.emit_area_b(f"{text}{dot}", depth=depth)


def _simple_statement_text(writer: FormatWriter, stmt: CobolStatement) -> str:
    if isinstance(stmt, NextSentenceStatement):
        return writer.kw("NEXT SENTENCE")
    if isinstance(stmt, CommitStatement):
        return writer.kw("COMMIT")
    if isinstance(stmt, RollbackStatement):
        return writer.kw("ROLLBACK WORK" if stmt.rollback_work else "ROLLBACK")
    if isinstance(stmt, FreeStatement):
        ptrs = " ".join(writer.ident(p) for p in stmt.pointer_names)
        return f"{writer.kw('FREE')} {ptrs}".strip()
    if isinstance(stmt, CopyStatement):
        return _copy_stmt_text(writer, stmt)
    if isinstance(stmt, EjectStatement):
        return writer.kw("EJECT")
    if isinstance(stmt, SkipStatement):
        return writer.kw(f"SKIP{stmt.lines}")
    return _simple_statement_text_ext(writer, stmt)


def _simple_statement_text_ext(writer: FormatWriter, stmt: CobolStatement) -> str:
    if isinstance(stmt, GenerateStatement):
        return f"{writer.kw('GENERATE')} {writer.ident(stmt.report_name or '')}".strip()
    if isinstance(stmt, (InitiateStatement, TerminateStatement)):
        names = " ".join(writer.ident(r) for r in stmt.report_names)
        return f"{writer.kw(stmt.statement_type)} {names}".strip()
    if isinstance(stmt, SuppressStatement):
        return writer.kw("SUPPRESS PRINTING" if stmt.printing else "SUPPRESS")
    if isinstance(stmt, RaiseStatement):
        ex = f" {writer.kw('EXCEPTION')}" if stmt.raise_type == "EXCEPTION" else ""
        return f"{writer.kw('RAISE')}{ex} {writer.ident(stmt.target or '')}".strip()
    if isinstance(stmt, ResumeStatement):
        tgt = (
            writer.kw("NEXT STATEMENT")
            if stmt.resumes_next_statement
            else writer.ident(stmt.target or "")
        )
        return f"{writer.kw('RESUME AT')} {tgt}".strip()
    if isinstance(stmt, ValidateStatement):
        targets = " ".join(writer.ident(t) for t in stmt.targets)
        return f"{writer.kw('VALIDATE')} {targets}".strip()
    return _fallback_statement_text(writer, stmt)


def _copy_stmt_text(writer: FormatWriter, stmt: CopyStatement) -> str:
    parts = [writer.kw("COPY"), writer.ident(stmt.copybook_name or "")]
    if stmt.library_name:
        parts.append(f"{writer.kw('OF')} {writer.ident(stmt.library_name)}")
    if stmt.suppressions:
        parts.append(writer.kw("SUPPRESS"))
    if stmt.replacements:
        reps = [
            f"{r.get('old', '')} {writer.kw('BY')} {r.get('new', '')}"
            for r in stmt.replacements
        ]
        parts.append(f"{writer.kw('REPLACING')} {' '.join(reps)}")
    return " ".join(parts)


def _fmt_communication(
    writer: FormatWriter, stmt: CobolStatement, depth: int, top_level: bool
) -> None:
    dot = "." if top_level else ""
    if isinstance(stmt, ReceiveStatement):
        parts = [
            writer.kw("RECEIVE"),
            writer.ident(stmt.cd_name or ""),
            writer.kw(stmt.mode or "MESSAGE"),
            writer.kw("INTO"),
            writer.literal_or_ident(stmt.into_target or ""),
        ]
        _emit_with_handlers(writer, stmt, " ".join(parts), depth, top_level)
        return
    if isinstance(stmt, SendStatement):
        parts = [writer.kw("SEND"), writer.ident(stmt.cd_name or "")]
        if stmt.from_identifier:
            parts.append(
                f"{writer.kw('FROM')} {writer.literal_or_ident(stmt.from_identifier)}"
            )
        if stmt.indicator:
            parts.append(
                f"{writer.kw('WITH')} {writer.literal_or_ident(stmt.indicator)}"
            )
        if stmt.advancing_mode:
            adv = f"{writer.kw(stmt.advancing_mode)} {writer.kw('ADVANCING')}"
            if stmt.advancing_value:
                adv += f" {writer.literal_or_ident(stmt.advancing_value)}"
            if stmt.advancing_unit:
                adv += f" {writer.kw(stmt.advancing_unit)}"
            parts.append(adv)
        if stmt.replacing_line:
            parts.append(writer.kw("REPLACING LINE"))
        writer.emit_area_b(" ".join(parts) + dot, depth=depth)
        return
    if isinstance(stmt, (EnableStatement, DisableStatement)):
        parts = [
            writer.kw(stmt.statement_type),
            writer.kw(stmt.mode or "INPUT"),
            writer.ident(stmt.cd_name or ""),
        ]
        if stmt.key:
            parts.append(f"{writer.kw('WITH KEY')} {writer.literal_or_ident(stmt.key)}")
        writer.emit_area_b(" ".join(parts) + dot, depth=depth)
        return
    if isinstance(stmt, PurgeStatement):
        writer.emit_area_b(
            f"{writer.kw('PURGE')} {writer.ident(stmt.cd_name or '')}{dot}",
            depth=depth,
        )


def _fallback_statement_text(writer: FormatWriter, stmt: CobolStatement) -> str:
    verb = writer.kw(stmt.statement_type or type(stmt).__name__)
    if stmt.operands:
        ops = " ".join(writer.literal_or_ident(str(o)) for o in stmt.operands)
        return f"{verb} {ops}"
    return verb


# ---------------------------------------------------------------------------
# Statement dispatch
# ---------------------------------------------------------------------------

_StatementHandler = Callable[["FormatWriter", Any, int, bool], None]

_DISPATCH: tuple[tuple[type[Any] | tuple[type[Any], ...], _StatementHandler], ...] = (
    (MoveStatement, _fmt_move),
    (ComputeStatement, _fmt_compute),
    ((AddStatement, SubtractStatement), _fmt_add_subtract),
    ((MultiplyStatement, DivideStatement), _fmt_multiply_divide),
    (IfStatement, _fmt_if),
    (EvaluateStatement, _fmt_evaluate),
    (PerformStatement, _fmt_perform),
    (SearchStatement, _fmt_search),
    (GoStatement, _fmt_goto),
    (StopStatement, _fmt_stop),
    (ExitStatement, _fmt_exit),
    (GobackStatement, _fmt_goback),
    (ContinueStatement, _fmt_continue),
    (CallStatement, _fmt_call),
    (EntryStatement, _fmt_entry),
    (IOOpenStatement, _fmt_open),
    (IOCloseStatement, _fmt_close),
    (IOReadStatement, _fmt_read),
    (IOWriteStatement, _fmt_write),
    (IORewriteStatement, _fmt_rewrite),
    (IODeleteStatement, _fmt_delete),
    (IOStartStatement, _fmt_start),
    (IOUnlockStatement, _fmt_unlock),
    (DisplayStatement, _fmt_display),
    (IOAcceptStatement, _fmt_accept),
    (StringStatement, _fmt_string),
    (UnstringStatement, _fmt_unstring),
    (InspectStatement, _fmt_inspect),
    (SetStatement, _fmt_set),
    (InitializeStatement, _fmt_initialize),
    ((SortStatement, MergeStatement), _fmt_sort_merge),
    (ReleaseStatement, _fmt_release),
    (ReturnStatement, _fmt_return),
    (ExecSQLStatement, _fmt_exec_sql),
    (ExecCicsStatement, _fmt_exec_cics),
    (ExecImsStatement, _fmt_exec_ims),
    (UseStatement, _fmt_use),
    (CancelStatement, _fmt_cancel),
    (AlterStatement, _fmt_alter),
    (XmlJsonStatement, _fmt_xml_json),
    (InvokeStatement, _fmt_invoke),
    (AllocateStatement, _fmt_allocate),
    (
        (
            SendStatement,
            ReceiveStatement,
            EnableStatement,
            DisableStatement,
            PurgeStatement,
        ),
        _fmt_communication,
    ),
)


def format_statement(
    writer: FormatWriter,
    stmt: CobolStatement,
    *,
    depth: int = 0,
    top_level: bool = True,
) -> None:
    """Format a single PROCEDURE DIVISION statement at *depth*."""
    for stmt_types, handler in _DISPATCH:
        if isinstance(stmt, stmt_types):
            handler(writer, stmt, depth, top_level)
            return
    _fmt_misc_simple(writer, stmt, depth, top_level)
