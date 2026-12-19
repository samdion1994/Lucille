"""DB2 date arithmetic, scalar functions and syntax that SQLite lacks, for
`USE REAL SQL` (:mod:`lucille.mock.runtime.db2_sqlite`).

- Labeled durations: ``CURRENT DATE - 30 DAYS`` and ``D + 1 MONTH`` become
  ``__LU_ADD_DURATION(left, n, 'UNIT')`` (SQLite would read ``- 30 DAYS`` as
  ``- 30 AS DAYS`` and answer a wrong number with SQLCODE 0).
- YEAR, MONTH, DAY, DAYS, DATE, TIMESTAMP, CHAR(date, ISO|USA|EUR|JIS),
  DECIMAL(x, p, s) and the infix ``CONCAT`` operator.
- ``FOR UPDATE [OF ...]`` at the end of a cursor's SELECT is dropped: the
  emulation has no locks, and SQLite refuses the clause.

Every rewrite works on the statement with its string literals masked
(``__LU_STR_n__``); a literal it adds goes to the same list, so the later
rewrites (host variables, exact arithmetic) never see its text.
"""

from __future__ import annotations

import calendar
import datetime as _dt
import re
import sqlite3
import threading
from collections.abc import Callable, Mapping
from dataclasses import dataclass
from decimal import ROUND_DOWN, Decimal, InvalidOperation, localcontext
from typing import Any, NoReturn

from lucille.mock.runtime._ebcdic import EBCDIC_TABLE

_UNITS = {
    "YEAR": "YEAR",
    "MONTH": "MONTH",
    "DAY": "DAY",
    "HOUR": "HOUR",
    "MINUTE": "MINUTE",
    "SECOND": "SECOND",
    "MICROSECOND": "MICROSECOND",
}
_SQL_IDENT = r'(?:"(?:[^"]|"")+"|[A-Za-z_#$@][A-Za-z0-9_#$@]*)'
_SQL_QUAL_IDENT = rf"{_SQL_IDENT}(?:\.{_SQL_IDENT})*"
_DURATION_SIMPLE_N_RE = re.compile(r"\d+(?:\.\d+)?|\?|__LU_SUBQ_\d+__")
_DURATION_IDENT_N_RE = re.compile(_SQL_QUAL_IDENT)
_DURATION_UNIT_RE = re.compile(
    r"\s+(?P<unit>YEAR|MONTH|DAY|HOUR|MINUTE|SECOND|MICROSECOND)S?\b(?!\s*\()",
    re.IGNORECASE,
)
_OPERAND_CHARS = set(
    "ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz0123456789_.$#@?"
)
_CONCAT_RE = re.compile(r"\bCONCAT\b(?!\s*\()", re.IGNORECASE)
_CHAR_FORMAT_RE = re.compile(
    r"(?P<head>\bCHAR\s*\((?:[^(),]|\([^()]*\))+,\s*)(?P<fmt>ISO|USA|EUR|JIS|LOCAL)"
    r"(?P<tail>\s*\))",
    re.IGNORECASE,
)
_FOR_UPDATE_RE = re.compile(
    rf"\s*\bFOR\s+UPDATE\b(?:\s+OF\s+{_SQL_QUAL_IDENT}(?:\s*,\s*{_SQL_QUAL_IDENT})*)?",
    re.IGNORECASE,
)
_DIGITS_CALL_RE = re.compile(r"\bDIGITS\s*\(", re.IGNORECASE)
_DIGITS_NAME_RE = re.compile(r"^:?[A-Za-z][A-Za-z0-9_-]*(?:\.[A-Za-z][A-Za-z0-9_-]*)?$")
_DECIMAL_LITERAL_RE = re.compile(
    r"^(?P<sign>[+-])?(?:(?P<whole>\d+)(?:\.(?P<frac>\d*))?|\.(?P<only>\d+))$"
)
_DECIMAL_CALL_RE = re.compile(r"^(?:DECIMAL|DEC)\s*\(", re.IGNORECASE)
#: Db2's largest DECIMAL precision; DIGITS never pads past it.
_MAX_DECIMAL_PRECISION = 31


def _skip_quoted(text: str, pos: int) -> int:
    """Index of the closing quote matching ``text[pos]`` (handling doubled
    escapes), or ``len(text) - 1`` if unterminated."""
    quote = text[pos]
    idx = pos + 1
    while idx < len(text):
        if text[idx] == quote:
            if idx + 1 < len(text) and text[idx + 1] == quote:
                idx += 2
                continue
            return idx
        idx += 1
    return len(text) - 1


def _skip_quoted_back(text: str, close_idx: int) -> int:
    """Index of the opening quote matching ``text[close_idx]`` (handling
    doubled escapes), or ``0`` if unterminated."""
    quote = text[close_idx]
    idx = close_idx - 1
    while idx >= 0:
        if text[idx] == quote:
            if idx > 0 and text[idx - 1] == quote:
                idx -= 2
                continue
            return idx
        idx -= 1
    return 0


def count_unquoted_params(text: str) -> int:
    """Count ``?`` parameter placeholders outside ``"..."`` and ``'...'`` quotes."""
    if "?" not in text:
        return 0
    count = 0
    idx = 0
    while idx < len(text):
        ch = text[idx]
        if ch in ('"', "'"):
            idx = _skip_quoted(text, idx) + 1
            continue
        if ch == "?":
            count += 1
        idx += 1
    return count


def _literal(text: str, literals: list[str]) -> str:
    literals.append("'" + text.replace("'", "''") + "'")
    return f"__LU_STR_{len(literals) - 1}__"


_CASE_END_RE = re.compile(r"\bEND$", re.IGNORECASE)
_CASE_END_TOKEN_RE = re.compile(r'"(?:[^"]|"")*"|[()]|\b(?:CASE|END)\b', re.IGNORECASE)


def _case_expr_start(text: str, end: int) -> int | None:
    """When ``text[:end]`` ends with ``END`` closing a ``CASE ... END``
    expression, return the index of its matching ``CASE``, else ``None``."""
    if _CASE_END_RE.search(text[:end]) is None:
        return None
    paren_depth = 0
    case_depth = 0
    for match in reversed(list(_CASE_END_TOKEN_RE.finditer(text[:end]))):
        raw = match.group(0)
        if raw.startswith('"'):
            continue
        tok = raw.upper()
        if tok == ")":
            paren_depth += 1
        elif tok == "(":
            paren_depth -= 1
            if paren_depth < 0:
                return None
        elif paren_depth == 0 and tok == "END":
            case_depth += 1
        elif paren_depth == 0 and tok == "CASE":
            case_depth -= 1
            if case_depth == 0:
                return match.start()
    return None


def _scan_paren_back(text: str, end: int) -> int:
    """Scan backward from a ``)`` at ``end - 1`` to its matching ``(``,
    skipping ``"..."`` and ``'...'`` quoted spans."""
    start = end
    depth = 0
    while start > 0:
        start -= 1
        ch = text[start]
        if ch in ('"', "'"):
            start = _skip_quoted_back(text, start)
        elif ch == ")":
            depth += 1
        elif ch == "(":
            depth -= 1
            if depth == 0:
                break
    return start


def _scan_operand_ident_back(text: str, start: int) -> int:
    """Scan backward over an identifier/qualifier chain, including quoted
    identifiers such as ``"MY DATE"``, ``c."MY DATE"``, and ``"S 1"."D)E"``."""
    while start > 0:
        ch = text[start - 1]
        if ch in ('"', "'"):
            start = _skip_quoted_back(text, start - 1)
        elif ch in _OPERAND_CHARS:
            start -= 1
        else:
            break
    return start


def _operand_start(text: str, end: int) -> int:
    """Where the operand that ends at *end* (spaces before it skipped)
    starts: a name, a host variable's ``?``, a literal's mask, a ``CASE ...
    END`` expression, or a call or parenthesised group with the name before
    it."""
    while end > 0 and text[end - 1] == " ":
        end -= 1
    case_start = _case_expr_start(text, end)
    if case_start is not None:
        return case_start
    start = end
    if start > 0 and text[start - 1] == ")":
        start = _function_name_start(text, _scan_paren_back(text, start))
    return _scan_operand_ident_back(text, start)


#: Words that may stand before a parenthesised group without being a
#: function called on it (``SELECT (A) + 1 DAY``, ``WHERE D > ... AND (X)``).
_NOT_FUNCTIONS = frozenset(
    "SELECT WHERE AND OR NOT ON BY SET WHEN THEN ELSE IN BETWEEN VALUES IS "
    "CASE END AS FROM INTO HAVING LIKE EXISTS ALL ANY SOME DISTINCT".split()
)


def _function_name_start(text: str, paren: int) -> int:
    """Where the function name before the ``(`` at *paren* starts when a
    space separates them (``DATE ('2026-01-01')``, as the SQL collector
    spaces it); *paren* itself when no function name is there."""
    before = paren
    while before > 0 and text[before - 1] == " ":
        before -= 1
    if before == paren:
        return paren  # no space: the loop after takes the name
    word_start = before
    while word_start > 0 and text[word_start - 1] in _OPERAND_CHARS:
        word_start -= 1
    word = text[word_start:before]
    if not word or not word[0].isalpha() or word.upper() in _NOT_FUNCTIONS:
        return paren
    return word_start


_CLAUSE_TOKEN_RE = re.compile(
    r'"(?:[^"]|"")*"|[()]|\b(?:SELECT|FROM|WHERE|GROUP|HAVING|ORDER|UNION|EXCEPT|'
    r"INTERSECT|SET|VALUES|INTO|ON|CASE|END|WHEN|THEN|ELSE)\b",
    re.IGNORECASE,
)
_PAREN_DELTA = {")": 1, "(": -1}
_CASE_DELTA = {"END": 1, "CASE": -1}
_ALIAS_END_RE = re.compile(
    r"^\s*(?:,|(?:\b(?:FROM|INTO|WHERE|GROUP|HAVING|ORDER|UNION|EXCEPT|"
    r"INTERSECT|LIMIT|OFFSET|FETCH|FOR|WITH)\b)|\)|$)",
    re.IGNORECASE,
)
_DATETIME_FUNCTIONS = frozenset(
    {
        "DATE",
        "TIME",
        "TIMESTAMP",
        "LAST_DAY",
        "__LU_CURRENT_DATE",
        "__LU_CURRENT_TIME",
        "__LU_CURRENT_TIMESTAMP",
        "__LU_ADD_DURATION",
    }
)
_DATETIME_WRAPPER_FUNCTIONS = frozenset({"COALESCE", "VALUE", "IFNULL", "NULLIF"})
_DATETIME_REGISTERS = frozenset({"CURRENT_DATE", "CURRENT_TIME", "CURRENT_TIMESTAMP"})
_FUNC_CALL_RE = re.compile(r"^([A-Za-z_][A-Za-z0-9_]*)\s*\((.*)\)$", re.DOTALL)
_LIT_MASK_RE = re.compile(r"^__LU_STR_(\d+)__$")
_COL_REF_RE = re.compile(rf"^{_SQL_IDENT}(?:\.{_SQL_IDENT})*$")
_SELECT_HEAD_RE = re.compile(r"^SELECT\s+(?:(?:DISTINCT|ALL)\s+)?", re.IGNORECASE)
_SUBQUERY_STOP_RE = re.compile(
    r'"(?:[^"]|"")*"|[()]|\b(?:FROM|UNION|EXCEPT|INTERSECT)\b', re.IGNORECASE
)
_TRAILING_AS_RE = re.compile(rf"\s+AS\s+{_SQL_IDENT}\s*$", re.IGNORECASE)
_CASE_HEAD_RE = re.compile(r"^CASE\b", re.IGNORECASE)
_CASE_BRANCH_TOKEN_RE = re.compile(
    r'"(?:[^"]|"")*"|[()]|\b(?:CASE|END|WHEN|THEN|ELSE)\b', re.IGNORECASE
)


_SUBQ_PLACEHOLDER_RE = re.compile(r"__LU_SUBQ_(\d+)__")


def _count_params(text: str, subq_params: Mapping[int, int] | None) -> int:
    """Count ``?`` placeholders in *text* outside quotes, including those
    inside masked ``__LU_SUBQ_k__`` subquery placeholders."""
    count = count_unquoted_params(text)
    if subq_params and "__LU_SUBQ_" in text:
        for match in _SUBQ_PLACEHOLDER_RE.finditer(text):
            count += subq_params.get(int(match.group(1)), 0)
    return count


@dataclass(frozen=True)
class _DatetimeCtx:
    literals: list[str]
    is_datetime_column: Callable[[str], bool] | None
    is_datetime_param: Callable[[int], bool] | None
    scope_datetime_column: Callable[[str], Callable[[str], bool]] | None = None
    subq_params: Mapping[int, int] | None = None


def _in_select_list(masked: str, pos: int) -> bool:
    """Whether *pos* sits at the top level of a SELECT projection list."""
    paren_depth = 0
    case_depth = 0
    for raw in reversed(_CLAUSE_TOKEN_RE.findall(masked[:pos])):
        if raw.startswith('"'):
            continue
        tok = str(raw).upper()
        if tok in _PAREN_DELTA:
            paren_depth += _PAREN_DELTA[tok]
            if paren_depth < 0:
                return False
        elif paren_depth == 0 and tok in _CASE_DELTA:
            case_depth += _CASE_DELTA[tok]
            if case_depth < 0:
                return False
        elif paren_depth == 0 and case_depth == 0:
            return tok == "SELECT"
    return False


def _unwrap_outer_parens(expr: str) -> str:
    """Strip balanced outer parentheses from *expr*."""
    text = expr.strip()
    while text.startswith("(") and text.endswith(")"):
        if _closing(text, 0) != len(text) - 1:
            break
        text = text[1:-1].strip()
    return text


def _split_top_level_args(text: str) -> list[str]:
    """Split comma-separated function arguments at parenthesis depth 0,
    skipping quoted spans."""
    args: list[str] = []
    depth = 0
    start = 0
    idx = 0
    while idx < len(text):
        ch = text[idx]
        if ch in ('"', "'"):
            idx = _skip_quoted(text, idx) + 1
            continue
        if ch == "(":
            depth += 1
        elif ch == ")":
            depth = max(depth - 1, 0)
        elif ch == "," and depth == 0:
            args.append(text[start:idx].strip())
            start = idx + 1
        idx += 1
    tail = text[start:].strip()
    if tail:
        args.append(tail)
    return args


def _find_depth0_select_stop(expr: str, start: int) -> int:
    """Index of the first depth-0 ``FROM`` / set-op keyword in *expr*."""
    depth = 0
    for match in _SUBQUERY_STOP_RE.finditer(expr, start):
        raw = match.group(0)
        if raw.startswith('"'):
            continue
        if raw == "(":
            depth += 1
        elif raw == ")":
            depth = max(depth - 1, 0)
        elif depth == 0:
            return match.start()
    return len(expr)


def _case_branch_spans(body: str) -> list[tuple[int, int]]:
    """Return ``(start, end)`` spans of depth-0 ``THEN`` / ``ELSE`` branches."""
    spans: list[tuple[int, int]] = []
    paren_depth = 0
    case_depth = 0
    branch_start: int | None = None
    for match in _CASE_BRANCH_TOKEN_RE.finditer(body):
        raw = match.group(0)
        if raw.startswith('"'):
            continue
        tok = raw.upper()
        if tok == "(":
            paren_depth += 1
        elif tok == ")":
            paren_depth = max(paren_depth - 1, 0)
        elif paren_depth == 0 and tok == "CASE":
            case_depth += 1
        elif paren_depth == 0 and tok == "END":
            case_depth = max(case_depth - 1, 0)
        elif paren_depth == 0 and case_depth == 0:
            if branch_start is not None:
                spans.append((branch_start, match.start()))
            branch_start = match.end() if tok in ("THEN", "ELSE") else None
    if branch_start is not None:
        spans.append((branch_start, len(body)))
    return spans


def _is_datetime_subquery(expr: str, ctx: _DatetimeCtx, param_index: int) -> bool:
    head = _SELECT_HEAD_RE.match(expr)
    if head is None:
        return False
    stop = _find_depth0_select_stop(expr, head.end())
    select_expr = _TRAILING_AS_RE.sub("", expr[head.end() : stop]).strip()
    sub_col = (
        ctx.scope_datetime_column(expr)
        if ctx.scope_datetime_column is not None
        else ctx.is_datetime_column
    )
    sub_ctx = _DatetimeCtx(
        literals=ctx.literals,
        is_datetime_column=sub_col,
        is_datetime_param=ctx.is_datetime_param,
        scope_datetime_column=ctx.scope_datetime_column,
        subq_params=ctx.subq_params,
    )
    return _is_datetime_expr(select_expr, sub_ctx, param_index)


def _is_datetime_case(expr: str, ctx: _DatetimeCtx, param_index: int) -> bool:
    if _CASE_HEAD_RE.match(expr) is None or _CASE_END_RE.search(expr) is None:
        return False
    body = expr[4:-3]
    for start, end in _case_branch_spans(body):
        branch = body[start:end].strip()
        branch_param = param_index + _count_params(body[:start], ctx.subq_params)
        if _is_datetime_expr(branch, ctx, branch_param):
            return True
    return False


def _is_datetime_call(expr: str, ctx: _DatetimeCtx, param_index: int) -> bool | None:
    """Return True/False if *expr* is a function call, or None if not a call."""
    m = _FUNC_CALL_RE.match(expr)
    if m is None:
        return None
    open_paren = expr.find("(")
    if _closing(expr, open_paren) != len(expr) - 1:
        return None
    fn = m.group(1).upper()
    if fn in _DATETIME_FUNCTIONS:
        return True
    if fn == "CAST" and _AS_DATETIME_RE.match(m.group(2).strip()) is not None:
        return True
    if fn in _DATETIME_WRAPPER_FUNCTIONS:
        arg_param = param_index
        for arg in _split_top_level_args(m.group(2)):
            if _is_datetime_expr(arg, ctx, arg_param):
                return True
            arg_param += _count_params(arg, ctx.subq_params)
        return False
    return False


def _is_datetime_expr(left: str, ctx: _DatetimeCtx, param_index: int) -> bool:
    """Whether *left* visibly produces a DB2 DATE, TIME, or TIMESTAMP."""
    expr = _unwrap_outer_parens(left)
    if expr == "?":
        return bool(
            ctx.is_datetime_param
            and param_index >= 0
            and ctx.is_datetime_param(param_index)
        )
    if lit := _LIT_MASK_RE.match(expr):
        raw = ctx.literals[int(lit.group(1))]
        return is_datetime_text(raw[1:-1].replace("''", "'"))
    if _SELECT_HEAD_RE.match(expr):
        return _is_datetime_subquery(expr, ctx, param_index)
    if _CASE_HEAD_RE.match(expr):
        return _is_datetime_case(expr, ctx, param_index)
    call_result = _is_datetime_call(expr, ctx, param_index)
    if call_result is not None:
        return call_result
    if expr.upper() in _DATETIME_REGISTERS:
        return True
    if _COL_REF_RE.match(expr) and ctx.is_datetime_column is not None:
        return bool(ctx.is_datetime_column(expr))
    return False


def is_datetime_expression(
    expr: str,
    literals: list[str],
    *,
    is_datetime_column: Callable[[str], bool] | None = None,
    is_datetime_param: Callable[[int], bool] | None = None,
    param_index: int = 0,
    scope_datetime_column: Callable[[str], Callable[[str], bool]] | None = None,
    subq_params: Mapping[int, int] | None = None,
) -> bool:
    """Whether *expr* visibly produces a DB2 DATE, TIME, or TIMESTAMP."""
    ctx = _DatetimeCtx(
        literals=literals,
        is_datetime_column=is_datetime_column,
        is_datetime_param=is_datetime_param,
        scope_datetime_column=scope_datetime_column,
        subq_params=subq_params,
    )
    return _is_datetime_expr(expr, ctx, param_index)


@dataclass(frozen=True)
class _DurationMatch:
    op_idx: int
    op: str
    n_start: int
    n_end: int
    end: int
    unit: str
    is_ident: bool


def _match_duration_atom(text: str, pos: int) -> tuple[int, bool] | None:
    """Match an unsigned duration count atom (parenthesized expression,
    number/param/subquery, identifier, or function call) at *pos*."""
    if pos >= len(text):
        return None
    if text[pos] == "(":
        close = _closing(text, pos)
        return (close + 1, False) if close > pos else None
    if (m := _DURATION_SIMPLE_N_RE.match(text, pos)) is not None:
        return m.end(), False
    if (m := _DURATION_IDENT_N_RE.match(text, pos)) is not None:
        word = m.group(0)
        if word.upper() in _NOT_FUNCTIONS or word.startswith("__LU_STR_"):
            return None
        end = m.end()
        paren = end
        while paren < len(text) and text[paren].isspace():
            paren += 1
        if paren < len(text) and text[paren] == "(":
            close = _closing(text, paren)
            if close < 0:
                return None
            end = close + 1
        return end, True
    return None


def _match_duration_count(text: str, n_start: int) -> tuple[int, bool] | None:
    """Match the (optionally unary-signed) numeric/parenthesized/identifier/
    function-call count of a duration at *n_start*, returning
    ``(n_end, is_ident_count)`` or ``None``."""
    pos = n_start
    while pos < len(text) and text[pos] in ("+", "-"):
        if text[pos : pos + 2] == "--":
            return None
        pos += 1
        while pos < len(text) and text[pos].isspace():
            pos += 1
    return _match_duration_atom(text, pos)


def _find_next_duration(text: str, pos: int) -> _DurationMatch | None:
    """Find the next ``[+-] <count> <UNIT>[S]`` duration outside quotes."""
    idx = pos
    while idx < len(text):
        ch = text[idx]
        if ch in ('"', "'"):
            idx = _skip_quoted(text, idx) + 1
            continue
        if ch in ("+", "-"):
            n_start = idx + 1
            while n_start < len(text) and text[n_start].isspace():
                n_start += 1
            counted = _match_duration_count(text, n_start)
            if counted is not None:
                n_end, is_ident = counted
                unit_m = _DURATION_UNIT_RE.match(text, n_end)
                if unit_m is not None:
                    return _DurationMatch(
                        op_idx=idx,
                        op=ch,
                        n_start=n_start,
                        n_end=n_end,
                        end=unit_m.end(),
                        unit=unit_m.group("unit").upper(),
                        is_ident=is_ident,
                    )
        idx += 1
    return None


def _should_skip_duration(
    masked: str,
    dm: _DurationMatch,
    start: int,
    left: str,
    ctx: _DatetimeCtx,
    allow_bare_alias: bool,
    param_offset: int,
) -> bool:
    if not left or left.upper() in _NOT_FUNCTIONS:
        return True
    if dm.is_ident:
        left_param = param_offset + _count_params(masked[:start], ctx.subq_params)
        return not _is_datetime_expr(left, ctx, left_param)
    if (
        allow_bare_alias
        and _in_select_list(masked, dm.op_idx)
        and _ALIAS_END_RE.match(masked[dm.end :]) is not None
    ):
        left_param = param_offset + _count_params(masked[:start], ctx.subq_params)
        return not _is_datetime_expr(left, ctx, left_param)
    return False


def rewrite_durations(
    masked: str,
    literals: list[str],
    *,
    is_datetime_column: Callable[[str], bool] | None = None,
    is_datetime_param: Callable[[int], bool] | None = None,
    allow_bare_alias: bool = True,
    scope_datetime_column: Callable[[str], Callable[[str], bool]] | None = None,
    param_offset: int = 0,
    subq_params: Mapping[int, int] | None = None,
) -> str:
    """Each ``left [+-] n UNIT(S)`` as ``__LU_ADD_DURATION(left, [+-]n,
    'UNIT')``, left to right, so ``D + 1 MONTH - 2 DAYS`` nests.

    Skips bare column aliases in top-level ``SELECT`` projection lists (such
    as ``SELECT AMT - 1 DAY FROM T``) when *left* is not a datetime
    expression, column, or datetime host variable. Identifier duration counts
    (``DT + N DAYS``) are rewritten only when *left* is a datetime expression.
    """
    ctx = _DatetimeCtx(
        literals=literals,
        is_datetime_column=is_datetime_column,
        is_datetime_param=is_datetime_param,
        scope_datetime_column=scope_datetime_column,
        subq_params=subq_params,
    )
    pos = 0
    while (dm := _find_next_duration(masked, pos)) is not None:
        start = _operand_start(masked, dm.op_idx)
        left = masked[start : dm.op_idx].strip()
        if _should_skip_duration(
            masked, dm, start, left, ctx, allow_bare_alias, param_offset
        ):
            pos = dm.op_idx + 1
            continue
        count_expr = masked[dm.n_start : dm.n_end]
        if count_expr.endswith(")"):
            open_paren = _scan_paren_back(count_expr, len(count_expr))
            if count_expr[open_paren] == "(":
                inner_offset = param_offset + _count_params(
                    masked[: dm.n_start + open_paren + 1], ctx.subq_params
                )
                inner_rw = rewrite_durations(
                    count_expr[open_paren + 1 : -1],
                    literals,
                    is_datetime_column=is_datetime_column,
                    is_datetime_param=is_datetime_param,
                    allow_bare_alias=False,
                    scope_datetime_column=scope_datetime_column,
                    param_offset=inner_offset,
                    subq_params=subq_params,
                )
                count_expr = f"{count_expr[: open_paren + 1]}{inner_rw})"
        if count_expr[:1] in ("+", "-"):
            count_expr = f"({count_expr})"
        unit = _literal(_UNITS[dm.unit], literals)
        call = f"__LU_ADD_DURATION({left}, {dm.op}{count_expr}, {unit})"
        masked = masked[:start] + call + masked[dm.end :]
        pos = start + len(call)
    return masked


_CAST_START_RE = re.compile(r"\bCAST\s*\(", re.IGNORECASE)
_AS_DECIMAL_RE = re.compile(
    r"^(?P<arg>.+?)\s+AS\s+(?:DEC(?:IMAL)?|NUM(?:ERIC)?)"
    r"(?:\s*\(\s*(?P<p>\d+)\s*(?:,\s*(?P<s>\d+)\s*)?\))?\s*$",
    re.IGNORECASE | re.DOTALL,
)
_AS_DATETIME_RE = re.compile(
    r"^(?P<arg>.+?)\s+AS\s+(?P<dt>DATE|TIME|TIMESTAMP)(?:\s*\(\s*\d+\s*\))?\s*$",
    re.IGNORECASE | re.DOTALL,
)


def _closing(text: str, open_at: int) -> int:
    """The index of the parenthesis closing the one at *open_at*, skipping
    quoted spans, or -1."""
    depth = 0
    at = open_at
    while at < len(text):
        ch = text[at]
        if ch in ('"', "'"):
            at = _skip_quoted(text, at) + 1
            continue
        if ch == "(":
            depth += 1
        elif ch == ")":
            depth -= 1
            if depth == 0:
                return at
        at += 1
    return -1


def _rewrite_cast_call(inner: str) -> str | None:
    """Rewrite the inside of ``CAST(...)`` to a DB2 scalar call, or ``None``."""
    stripped = inner.strip()
    if (dec := _AS_DECIMAL_RE.match(stripped)) is not None:
        return (
            f"DECIMAL({dec.group('arg')}, {dec.group('p') or 5}, {dec.group('s') or 0})"
        )
    if (dt := _AS_DATETIME_RE.match(stripped)) is not None:
        return f"{dt.group('dt').upper()}({dt.group('arg')})"
    return None


def _rewrite_cast_decimal(masked: str) -> str:
    """Rewrite ``CAST(x AS DECIMAL|NUMERIC[(p[,s])])`` to ``DECIMAL(x, p, s)``
    and ``CAST(x AS DATE|TIME|TIMESTAMP)`` to ``DATE(x)``/``TIME(x)``/
    ``TIMESTAMP(x)``; *x* may hold parentheses and nested casts."""
    start = 0
    while (m := _CAST_START_RE.search(masked, start)) is not None:
        close = _closing(masked, m.end() - 1)
        if close < 0:
            break
        inner = _rewrite_cast_decimal(masked[m.end() : close])
        call = _rewrite_cast_call(inner)
        if call is None:
            masked = masked[: m.end()] + inner + masked[close:]
            # the inner casts are done: resume past this one's ")"
            start = m.end() + len(inner) + 1
            continue
        masked = masked[: m.start()] + call + masked[close + 1 :]
        start = m.start() + len(call)
    return masked


def strip_for_update(masked: str) -> str:
    """Remove ``FOR UPDATE [OF ...]`` clauses from *masked*."""
    return _FOR_UPDATE_RE.sub("", masked).rstrip()


def _digits_shape(text: str) -> tuple[int, int] | None:
    """(precision, scale) of a DECIMAL literal or DECIMAL/DEC call, or None
    when *text* does not carry one."""
    if (literal := _DECIMAL_LITERAL_RE.fullmatch(text)) is not None:
        whole = literal.group("whole") or ""
        frac = literal.group("frac")
        if frac is None:
            frac = literal.group("only") or ""
        precision = len(whole + frac)
        if not 1 <= precision <= _MAX_DECIMAL_PRECISION:
            return None
        return precision, len(frac)
    if _DECIMAL_CALL_RE.match(text) is None:
        return None
    open_paren = text.find("(")
    if _closing(text, open_paren) != len(text) - 1:
        return None
    args = _split_top_level_args(text[open_paren + 1 : -1])
    if not 1 <= len(args) <= 3:
        return None
    try:
        precision = int(args[1].strip()) if len(args) >= 2 else 15
        scale = int(args[2].strip()) if len(args) >= 3 else 0
    except ValueError:
        return None
    if (
        precision < 1
        or not 0 <= scale <= precision
        or precision > _MAX_DECIMAL_PRECISION
    ):
        return None
    return precision, scale


def _digits_call(arg: str, literals: list[str]) -> str | None:
    """Rewrite one ``DIGITS(arg)`` to the call that carries its precision,
    or None when *arg* has no shape the translation can tell."""
    text = _unwrap_outer_parens(arg)
    if _DIGITS_NAME_RE.fullmatch(text) is not None:
        return f"__LU_DIGITS({text}, {_literal(text.upper(), literals)})"
    shape = _digits_shape(text)
    if shape is None:
        return None
    precision, scale = shape
    value_expr = (
        _literal(text, literals)
        if _DECIMAL_LITERAL_RE.fullmatch(text) is not None
        else arg
    )
    return f"__LU_DIGITS_SCALED({value_expr}, {precision}, {scale})"


def _rewrite_digits(masked: str, literals: list[str]) -> str:
    out: list[str] = []
    start, pos = 0, 0
    while (match := _DIGITS_CALL_RE.search(masked, pos)) is not None:
        open_paren = match.end() - 1
        close = _closing(masked, open_paren)
        if close < 0:
            break
        arg = _rewrite_digits(masked[open_paren + 1 : close], literals)
        call = _digits_call(arg.strip(), literals)
        if call is None:
            out.append(masked[start : open_paren + 1])
            out.append(arg)
            out.append(")")
        else:
            out.append(masked[start : match.start()])
            out.append(call)
        start = pos = close + 1
    out.append(masked[start:])
    return "".join(out)


def rewrite_syntax(masked: str, literals: list[str]) -> str:
    """DB2 forms SQLite does not parse: infix CONCAT, CHAR's format word,
    a trailing FOR UPDATE [OF ...], CAST to DECIMAL/DATE/TIME/TIMESTAMP, and
    DIGITS of a name, literal, CAST or DECIMAL call (which is given its
    precision and scale)."""
    masked = strip_for_update(masked)
    masked = _CONCAT_RE.sub("||", masked)
    # CAST(x AS DECIMAL/DATE/TIME/TIMESTAMP) -> scalar DB2 functions
    masked = _rewrite_cast_decimal(masked)
    masked = _CHAR_FORMAT_RE.sub(
        lambda m: (
            m.group("head")
            + _literal(m.group("fmt").upper(), literals)
            + m.group("tail")
        ),
        masked,
    )
    return _rewrite_digits(masked, literals)


# -- values ------------------------------------------------------------------

_DATE_RE = re.compile(r"^(\d{4})-(\d{2})-(\d{2})$")
_TS_RE = re.compile(
    r"^(\d{4})-(\d{2})-(\d{2})[- T](\d{2})[.:](\d{2})[.:](\d{2})(?:[.,](\d{1,6}))?$"
)
_TIME_RE = re.compile(r"^(\d{2})[.:](\d{2})[.:](\d{2})$")


class _InvalidDatetime(ValueError):
    """A recognized datetime shape whose calendar date or clock time is invalid."""


def _parse(value: Any) -> tuple[str, _dt.datetime] | None:
    """(kind, value) of a DB2 date, timestamp or time: its ISO text, a USA
    (``MM/DD/YYYY``) or EUR (``DD.MM.YYYY``) date, a USA (``01:45 PM``) or
    JIS (``13:45:00``) time, as Db2 takes each wherever one is expected."""
    if value is None:
        return None
    text = str(value).strip()
    try:
        other = _other_shape(text)
        if other is not None:
            return other
        if m := _DATE_RE.match(text):
            return "date", _dt.datetime(int(m[1]), int(m[2]), int(m[3]))
        if m := _TS_RE.match(text):
            micro = int((m[7] or "0").ljust(6, "0"))
            year, month, day, hour, minute, second = (int(m[i]) for i in range(1, 7))
            return "timestamp", _dt.datetime(
                year, month, day, hour, minute, second, micro
            )
        if m := _TIME_RE.match(text):
            return "time", _dt.datetime(2000, 1, 1, int(m[1]), int(m[2]), int(m[3]))
    except (ValueError, OverflowError) as exc:
        raise _InvalidDatetime(f"{text!r}: {exc}") from exc
    return None


def _parse_or_raise_datetime(value: Any) -> tuple[str, _dt.datetime] | None:
    """_parse for a scalar function: an invalid calendar value raises with
    the datetime error flag set, so the engine answers SQLCODE -181."""
    try:
        return _parse(value)
    except _InvalidDatetime as exc:
        _raise_datetime_error(f"invalid datetime value: {exc}")


def is_datetime_text(value: Any) -> bool:
    """Whether *value* parses as a DB2 DATE, TIME, or TIMESTAMP string."""
    if not isinstance(value, str):
        return False
    try:
        return _parse(value) is not None
    except ValueError:
        return False


#: The other date shapes Db2 takes as input: USA and EUR.
_USA_DATE_RE = re.compile(r"^(\d{1,2})/(\d{1,2})/(\d{4})$")
_EUR_DATE_RE = re.compile(r"^(\d{1,2})\.(\d{1,2})\.(\d{4})$")
_USA_TIME_RE = re.compile(r"^(\d{1,2}):(\d{2})(?::(\d{2}))?\s*(AM|PM)$", re.I)


def _other_shape(text: str) -> tuple[str, _dt.datetime] | None:
    """A USA / EUR date or a USA time; ValueError for one out of range."""
    if m := _USA_DATE_RE.match(text):
        return "date", _dt.datetime(int(m[3]), int(m[1]), int(m[2]))
    if m := _EUR_DATE_RE.match(text):
        return "date", _dt.datetime(int(m[3]), int(m[2]), int(m[1]))
    if m := _USA_TIME_RE.match(text):
        hour, minute, second = int(m[1]), int(m[2]), int(m[3] or 0)
        if not 1 <= hour <= 12:
            raise ValueError(text)
        hour = hour % 12 + (12 if m[4].upper() == "PM" else 0)
        return "time", _dt.datetime(2000, 1, 1, hour, minute, second)
    return None


def to_iso(kind: str, value: Any) -> Any:
    """*value* as Db2 stores a *kind* (``date``, ``time``, ``timestamp``)
    given in any of the formats Db2 takes (USA, EUR, JIS): its ISO text
    (``2025-06-15``, ``13.45.00``). Anything else comes back as it is, for
    the -181 check to refuse."""
    if not isinstance(value, str):
        return value
    try:
        parsed = _parse(value)
    except ValueError:
        return value
    if parsed is None or parsed[0] != kind:
        return value
    return _render(kind, parsed[1])


def _valid(kind: str, value: Any) -> int:
    """1 when *value* is a valid Db2 *kind* (``date``, ``time``,
    ``timestamp``) string, else 0: a column of that type refuses it
    (SQLCODE -181)."""
    text = str(value).strip() if isinstance(value, str) else ""
    try:
        if kind == "date":
            usa, eur = _USA_DATE_RE.match(text), _EUR_DATE_RE.match(text)
            if usa:
                _dt.date(int(usa[3]), int(usa[1]), int(usa[2]))
                return 1
            if eur:
                _dt.date(int(eur[3]), int(eur[2]), int(eur[1]))
                return 1
        usa_time = _USA_TIME_RE.match(text) if kind == "time" else None
        if usa_time:
            hour, minute = int(usa_time[1]), int(usa_time[2])
            second = int(usa_time[3] or 0)
            return 1 if 1 <= hour <= 12 and minute < 60 and second < 60 else 0
        found = _parse(text)
    except ValueError:
        return 0
    return 1 if found is not None and found[0] == kind else 0


def _format_date_iso(value: _dt.date) -> str:
    return f"{value.year:04d}-{value.month:02d}-{value.day:02d}"


def _format_time_iso(value: _dt.datetime) -> str:
    return f"{value.hour:02d}.{value.minute:02d}.{value.second:02d}"


def _format_timestamp_iso(value: _dt.datetime) -> str:
    return (
        f"{value.year:04d}-{value.month:02d}-{value.day:02d}"
        f"-{value.hour:02d}.{value.minute:02d}.{value.second:02d}"
        f".{value.microsecond:06d}"
    )


def _render(kind: str, value: _dt.datetime) -> str:
    if kind == "date":
        return _format_date_iso(value)
    if kind == "time":
        return _format_time_iso(value)
    return _format_timestamp_iso(value)


def _add_months(value: _dt.datetime, months: int) -> _dt.datetime:
    """Db2's month arithmetic: the day is kept, or the month's last day
    when the month is shorter (2026-01-31 + 1 MONTH is 2026-02-28)."""
    total = value.year * 12 + value.month - 1 + months
    year, month = divmod(total, 12)
    day = min(value.day, calendar.monthrange(year, month + 1)[1])
    return value.replace(year=year, month=month + 1, day=day)


_STEP = {
    "DAY": _dt.timedelta(days=1),
    "HOUR": _dt.timedelta(hours=1),
    "MINUTE": _dt.timedelta(minutes=1),
    "SECOND": _dt.timedelta(seconds=1),
    "MICROSECOND": _dt.timedelta(microseconds=1),
}
_VALID_DURATION_UNITS: dict[str, frozenset[str]] = {
    "date": frozenset({"YEAR", "MONTH", "DAY"}),
    "time": frozenset({"HOUR", "MINUTE", "SECOND"}),
    "timestamp": frozenset(_UNITS),
}


def _raise_duration_error(message: str) -> NoReturn:
    _STATE.duration_error = True
    raise ValueError(message)


def _normalize_duration_unit(unit: Any) -> str:
    """Validate and canonicalize a DB2 duration unit (accepting plural ``S``)."""
    if unit is None:
        _raise_duration_error("duration unit cannot be None")
    raw = str(unit).strip().upper()
    if raw in _UNITS:
        return raw
    if raw.endswith("S") and raw[:-1] in _UNITS:
        return raw[:-1]
    _raise_duration_error(f"unknown duration unit: {unit!r}")


def _apply_duration(
    kind: str, moment: _dt.datetime, count: int, name: str
) -> _dt.datetime:
    try:
        if name == "YEAR":
            return _add_months(moment, 12 * count)
        if name == "MONTH":
            return _add_months(moment, count)
        if kind == "time":
            return moment + (_STEP[name] * count) % _dt.timedelta(days=1)
        return moment + _STEP[name] * count
    except (ValueError, OverflowError) as exc:
        _raise_duration_error(f"duration arithmetic overflow: {exc}")


def add_duration(value: Any, amount: Any, unit: Any) -> str | None:
    """*value* (a date, timestamp or time) plus *amount* of *unit*."""
    name = _normalize_duration_unit(unit)
    try:
        parsed = _parse(value)
    except ValueError as exc:
        _raise_duration_error(f"invalid datetime value {value!r}: {exc}")
    if parsed is None or amount is None:
        return None
    kind, moment = parsed
    if name not in _VALID_DURATION_UNITS[kind]:
        _raise_duration_error(f"duration unit {name} is not valid for {kind}")
    try:
        dec_amount = Decimal(str(amount).strip())
    except InvalidOperation:
        return None
    if not dec_amount.is_finite() or dec_amount.adjusted() > 30:
        _raise_duration_error(f"duration amount is out of range: {amount!r}")
    count = int(dec_amount.to_integral_value(rounding=ROUND_DOWN))
    return _render(kind, _apply_duration(kind, moment, count, name))


def _part(attribute: str) -> Callable[[Any], int | None]:
    def get(value: Any) -> int | None:
        parsed = _parse_or_raise_datetime(value)
        return None if parsed is None else int(getattr(parsed[1], attribute))

    return get


def days(value: Any) -> int | None:
    """DAYS: 1 for 0001-01-01."""
    parsed = _parse_or_raise_datetime(value)
    return None if parsed is None else parsed[1].toordinal()


def date(value: Any) -> str | None:
    if isinstance(value, int):
        return _format_date_iso(_dt.date.fromordinal(value))
    parsed = _parse_or_raise_datetime(value)
    return None if parsed is None else _format_date_iso(parsed[1])


def timestamp(*args: Any) -> str | None:
    """TIMESTAMP(ts), TIMESTAMP(date) or TIMESTAMP(date, time)."""
    parsed = _parse_or_raise_datetime(args[0]) if args else None
    if parsed is None:
        return None
    moment = parsed[1]
    if len(args) > 1 and (clock := _parse_or_raise_datetime(args[1])) is not None:
        moment = moment.replace(
            hour=clock[1].hour, minute=clock[1].minute, second=clock[1].second
        )
    return _render("timestamp", moment)


def _format_date_style(moment: _dt.datetime, name: str) -> str:
    if name == "USA":
        return f"{moment.month:02d}/{moment.day:02d}/{moment.year:04d}"
    if name == "EUR":
        return f"{moment.day:02d}.{moment.month:02d}.{moment.year:04d}"
    return _format_date_iso(moment)


_TIME_FORMATS = {
    "ISO": "%H.%M.%S",
    "EUR": "%H.%M.%S",
    "JIS": "%H:%M:%S",
    "USA": "%I:%M %p",
}


def char(value: Any, form: Any = None) -> str | None:
    """CHAR(x), CHAR(date-or-time, ISO|USA|EUR|JIS) and CHAR(text, length)."""
    if value is None:
        return None
    if form is None:
        return str(value)
    if isinstance(form, int):
        return str(value)[:form].ljust(form)
    name = str(form).upper()
    parsed = _parse_or_raise_datetime(value)
    if parsed is None:
        return str(value)
    kind, moment = parsed
    if kind == "time":
        return moment.strftime(_TIME_FORMATS.get(name, "%H.%M.%S"))
    if kind == "timestamp":
        return _render(kind, moment)
    return _format_date_style(moment, name)


#: Per-thread UDF error flags: SQLite reports only that a function raised,
#: and the engine reads these to answer SQLCODE -406 (DECIMAL range), -181
#: (invalid datetime value) or -182 (invalid datetime/duration arithmetic).
#: Cleared before every statement execution on the current thread.
_STATE = threading.local()


def clear_range_error() -> None:
    """Clear the current thread's DECIMAL range error flag."""
    _STATE.range_error = False


def take_range_error() -> bool:
    """Whether the statement that just failed was a DECIMAL range error
    (the flag is cleared)."""
    was = bool(getattr(_STATE, "range_error", False))
    _STATE.range_error = False
    return was


def clear_duration_error() -> None:
    """Clear the current thread's invalid duration error flag."""
    _STATE.duration_error = False


def take_duration_error() -> bool:
    """Whether the statement that just failed was an invalid duration
    operation (the flag is cleared)."""
    was = bool(getattr(_STATE, "duration_error", False))
    _STATE.duration_error = False
    return was


def clear_datetime_error() -> None:
    """Clear the current thread's invalid datetime error flag."""
    _STATE.datetime_error = False


def take_datetime_error() -> bool:
    """Whether the statement that just failed had an invalid datetime value
    (the flag is cleared)."""
    was = bool(getattr(_STATE, "datetime_error", False))
    _STATE.datetime_error = False
    return was


def _raise_datetime_error(message: str) -> NoReturn:
    _STATE.datetime_error = True
    raise ValueError(message)


def _raise_range_error(value: Any, precision: Any, scale: Any) -> NoReturn:
    _STATE.range_error = True
    raise ValueError(f"DECIMAL: {value} does not fit ({precision},{scale})")


def decimal_text(value: Any, precision: Any = 15, scale: Any = 0) -> str | None:
    """DECIMAL(x, p, s) as a select-list item hands it to a host variable:
    its text keeps the scale (``4.00``), which a text host variable shows."""
    number = decimal(value, precision, scale)
    if number is None:
        return None
    scale_i = int(scale)
    return format(Decimal(str(number)).quantize(Decimal(1).scaleb(-scale_i)), "f")


def midnight_seconds(value: Any) -> int | None:
    """MIDNIGHT_SECONDS(time or timestamp): seconds since midnight."""
    parsed = _parse_or_raise_datetime(value)
    if parsed is None or parsed[0] == "date":
        return None
    moment = parsed[1]
    return moment.hour * 3600 + moment.minute * 60 + moment.second


def _split_top(text: str) -> list[tuple[int, int]]:
    """Spans of *text* between its top-level commas (quotes and parentheses
    honoured)."""
    spans: list[tuple[int, int]] = []
    depth, start, quote = 0, 0, False
    for i, char in enumerate(text):
        if char == "'":
            quote = not quote
        elif quote:
            continue
        elif char == "(":
            depth += 1
        elif char == ")":
            depth -= 1
        elif char == "," and depth == 0:
            spans.append((start, i))
            start = i + 1
    spans.append((start, len(text)))
    return spans


_SELECT_HEAD = re.compile(r"^\s*SELECT\s+(?:DISTINCT\s+|ALL\s+)?", re.I)
_DECIMAL_ITEM = re.compile(r"^(\s*)(?:DECIMAL|DEC)(\s*\(.*\))(\s*)$", re.I | re.S)


def _top_level_from(sql: str, start: int) -> int:
    depth, quote = 0, False
    for match in re.finditer(r"'|\(|\)|\bFROM\b", sql[start:], re.I):
        token = match.group(0)
        if token == "'":
            quote = not quote
        elif quote:
            continue
        elif token == "(":
            depth += 1
        elif token == ")":
            depth -= 1
        elif depth == 0:
            return start + match.start()
    return len(sql)


#: A compound query: its ORDER BY names result columns, which as text
#: would sort 10.00 before 2.00.
_COMPOUND = re.compile(r"\b(?:UNION|EXCEPT|INTERSECT)\b", re.I)
_ORDER_BY = re.compile(r"\bORDER\s+BY\b", re.I)
#: The end of an ORDER BY clause.
_ORDER_END = re.compile(
    r"\b(?:FETCH|FOR|OPTIMIZE|QUERYNO|WITH|LIMIT|OFFSET|SKIP)\b", re.I
)
_QUOTED = re.compile(r"'(?:[^']|'')*'")


def text_decimal_items(sql: str) -> str:
    """*sql* (a translated SELECT) with each select-list item that is a
    whole ``DECIMAL(x, p, s)`` call computed by :func:`decimal_text`: its
    value goes straight to a host variable, which shows the scale. Equal
    values give equal text, so DISTINCT, GROUP BY and UNION compare them
    as before; an ``ORDER BY n`` naming one sorts by the number."""
    head = _SELECT_HEAD.match(sql)
    # literals blanked at the same length: 'DISTINCT' in one is no clause
    masked = _QUOTED.sub(lambda m: "'" + "_" * (len(m.group(0)) - 2) + "'", sql)
    order = _ORDER_BY.search(masked)
    if head is None or (order is not None and _COMPOUND.search(masked)):
        # a compound query's ORDER BY sorts the result columns: they stay
        # numbers
        return sql
    end = _top_level_from(sql, head.end())
    items = sql[head.end() : end]
    out, last, numeric = [], 0, {}
    for position, (begin, stop) in enumerate(_split_top(items), start=1):
        found = _DECIMAL_ITEM.match(items[begin:stop])
        if found is None or len(_split_top(found.group(2).strip()[1:-1])) != 3:
            continue
        numeric[position] = items[begin:stop].strip()
        out.append(items[last:begin])
        out.append(f"{found.group(1)}__LU_DECIMAL_TEXT{found.group(2)}{found.group(3)}")
        last = stop
    if not out:
        return sql
    out.append(items[last:])
    tail = sql[end:]
    if order is not None and order.start() >= end:
        tail = _numeric_order(tail, order.start() - end, numeric)
    return sql[: head.end()] + "".join(out) + tail


def _numeric_order(tail: str, at: int, numeric: dict[int, str]) -> str:
    """*tail* with each ``ORDER BY`` position (from *at*) that names a
    text-computed DECIMAL item replaced by that item's numeric call."""
    stop = _ORDER_END.search(tail, at)
    clause_end = stop.start() if stop else len(tail)

    def swap(m: re.Match[str]) -> str:
        expr = numeric.get(int(m.group(2)))
        return f"{m.group(1)}{expr}" if expr else m.group(0)

    clause = re.sub(r"((?:\bBY|,)\s*)(\d+)\b", swap, tail[at:clause_end], flags=re.I)
    return tail[:at] + clause + tail[clause_end:]


def decimal(value: Any, precision: Any = 15, scale: Any = 0) -> int | float | None:
    """DECIMAL(x, p, s): the decimals past *scale* cut, as Db2 does; more
    whole digits than ``p - s`` is a numeric range error (-406)."""
    if value is None:
        return None
    try:
        number = Decimal(str(value).strip())
    except InvalidOperation:
        return None
    scale_i, prec_i = int(scale), int(precision)
    if not number.is_finite():
        _raise_range_error(value, precision, scale)
    try:
        cut = number.quantize(Decimal(1).scaleb(-scale_i), rounding=ROUND_DOWN)
    except InvalidOperation:
        _raise_range_error(value, precision, scale)
    whole = abs(int(cut))
    if whole and len(str(whole)) > prec_i - scale_i:
        _raise_range_error(value, precision, scale)
    return int(cut) if scale_i == 0 else float(cut)


def digits(value: Any, precision: int, scale: int) -> str | None:
    """DIGITS: the absolute value's digits, *scale* decimals included, with
    leading zeros up to *precision* (``00042`` for 42 in a DECIMAL(5,0))."""
    if not 1 <= precision <= _MAX_DECIMAL_PRECISION or not 0 <= scale <= precision:
        raise ValueError(f"DIGITS: precision/scale out of range ({precision},{scale})")
    if value is None:
        return None
    try:
        with localcontext() as context:
            context.prec = max(context.prec, precision)
            number = abs(Decimal(str(value).strip()))
            shown = number.quantize(Decimal(1).scaleb(-scale), rounding=ROUND_DOWN)
    except InvalidOperation:
        return re.sub(r"[^0-9]", "", str(value))
    text = format(shown, "f").replace(".", "")
    if precision == scale and text.startswith("0"):
        text = text[1:]
    return text.zfill(precision)


def digits_text(value: Any) -> str:
    """DIGITS of a value whose precision and scale are not known: an
    integer's own digits, a float's decimal value without the trailing float
    zero (``5.0`` is ``5``, not ``50``), and every digit of text."""
    if isinstance(value, bool):
        return str(int(value))
    if isinstance(value, int):
        return str(abs(value))
    if isinstance(value, float):
        try:
            number = Decimal(str(abs(value)))
        except InvalidOperation:
            number = None
        if number is not None and number.is_finite():
            return re.sub(r"[^0-9]", "", format(number.normalize(), "f"))
    if isinstance(value, bytes):
        value = value.decode("latin-1", errors="replace")
    return re.sub(r"[^0-9]", "", str(value))


def time(value: Any) -> str | None:
    """TIME(x): the time of a timestamp or time, in Db2's ``HH.MM.SS``."""
    parsed = _parse_or_raise_datetime(value)
    return None if parsed is None else _format_time_iso(parsed[1])


def dayofweek(value: Any) -> int | None:
    """DAYOFWEEK: 1 for Sunday to 7 for Saturday."""
    parsed = _parse_or_raise_datetime(value)
    return None if parsed is None else parsed[1].isoweekday() % 7 + 1


def last_day(value: Any) -> str | None:
    """LAST_DAY: the last day of the date's month; a timestamp keeps its
    time of day (the mock holds every column as text, so a timestamp is
    told by its shape)."""
    parsed = _parse_or_raise_datetime(value)
    if parsed is None:
        return None
    kind, moment = parsed
    last = moment.replace(day=calendar.monthrange(moment.year, moment.month)[1])
    return _render("timestamp" if kind == "timestamp" else "date", last)


def posstr(source: Any, search: Any) -> int | None:
    """POSSTR(s, search): where *search* starts in *s*, from 1; 0 if absent."""
    if source is None or search is None:
        return None
    return str(source).find(str(search)) + 1


def translate(source: Any, to: Any = None, start: Any = None, pad: Any = " ") -> Any:
    """TRANSLATE(s): *s* in upper case; TRANSLATE(s, to, from[, pad]): each
    character of *from* in *s* replaced by the one at its place in *to*
    (*pad* past the end of *to*)."""
    if source is None:
        return None
    text = str(source)
    if to is None:
        return text.upper()
    targets, fill = str(to), (str(pad) or " ")[0]
    if start is None:
        # the default from-string: every byte X'00' to X'FF', in EBCDIC
        # order, so a character's EBCDIC code picks its place in *to*
        codes = text.encode("latin-1", errors="replace").translate(EBCDIC_TABLE)
        return "".join(targets[code] if code < len(targets) else fill for code in codes)
    table: dict[str, str] = {}
    for index, char in enumerate(str(start)):
        table.setdefault(char, targets[index] if index < len(targets) else fill)
    return "".join(table.get(char, char) for char in text)


def hex_text(value: Any) -> str | None:
    """HEX(s) of character data: its EBCDIC (code page 037) bytes, as Db2
    for z/OS holds them (``'0001'`` is ``F0F0F0F1``)."""
    if value is None:
        return None
    if isinstance(value, bytes):
        return value.hex().upper()
    data = str(value).encode("latin-1", errors="replace").translate(EBCDIC_TABLE)
    return data.hex().upper()


#: VARCHAR_FORMAT's format elements, longest first.
_FORMAT_ELEMENTS = (
    ("NNNNNN", "%f"),
    ("YYYY", "%Y"),
    ("HH24", "%H"),
    ("HH12", "%I"),
    ("MM", "%m"),
    ("DD", "%d"),
    ("HH", "%I"),  # HH is HH12
    ("MI", "%M"),
    ("SS", "%S"),
    ("YY", "%y"),
)


def varchar_format(value: Any, form: Any = "YYYY-MM-DD-HH24.MI.SS.NNNNNN") -> Any:
    """VARCHAR_FORMAT(timestamp, format) for the common elements (YYYY, YY,
    MM, DD, HH24, HH12, HH, MI, SS, NNNNNN)."""
    parsed = _parse_or_raise_datetime(value)
    if parsed is None or form is None:
        return None
    moment = parsed[1]
    text, out = str(form).upper(), []
    while text:
        for element, code in _FORMAT_ELEMENTS:
            if text.startswith(element):
                out.append(f"{moment.year:04d}" if element == "YYYY" else code)
                text = text[len(element) :]
                break
        else:
            out.append(text[0].replace("%", "%%"))
            text = text[1:]
    return moment.strftime("".join(out))


def register_date_functions(conn: sqlite3.Connection) -> None:
    """The functions above, under their DB2 names."""
    conn.create_function("__LU_ADD_DURATION", 3, add_duration, deterministic=True)
    for name, attribute in (
        ("YEAR", "year"),
        ("MONTH", "month"),
        ("DAY", "day"),
        ("HOUR", "hour"),
        ("MINUTE", "minute"),
        ("SECOND", "second"),
        ("MICROSECOND", "microsecond"),
    ):
        conn.create_function(name, 1, _part(attribute), deterministic=True)
    conn.create_function("TIME", 1, time, deterministic=True)
    conn.create_function("DAYOFWEEK", 1, dayofweek, deterministic=True)
    conn.create_function("LAST_DAY", 1, last_day, deterministic=True)
    conn.create_function("POSSTR", 2, posstr, deterministic=True)
    conn.create_function("TRANSLATE", -1, translate, deterministic=True)
    conn.create_function("HEX", 1, hex_text, deterministic=True)
    conn.create_function("VARCHAR_FORMAT", -1, varchar_format, deterministic=True)
    conn.create_function("DAYS", 1, days, deterministic=True)
    conn.create_function("DATE", 1, date, deterministic=True)
    conn.create_function("TIMESTAMP", -1, timestamp, deterministic=True)
    conn.create_function("CHAR", 1, char, deterministic=True)
    conn.create_function("CHAR", 2, char, deterministic=True)
    for name in ("DECIMAL", "DEC"):
        conn.create_function(name, 2, decimal, deterministic=True)
        conn.create_function(name, 3, decimal, deterministic=True)
    conn.create_function("__LU_DECIMAL_TEXT", 3, decimal_text, deterministic=True)
    conn.create_function("MIDNIGHT_SECONDS", 1, midnight_seconds, deterministic=True)
    for kind in ("date", "time", "timestamp"):
        conn.create_function(
            f"__LU_ISO_{kind.upper()}",
            1,
            lambda value, kind=kind: to_iso(kind, value),
            deterministic=True,
        )
        conn.create_function(
            f"__LU_VALID_{kind.upper()}",
            1,
            lambda value, kind=kind: _valid(kind, value),
            deterministic=True,
        )
