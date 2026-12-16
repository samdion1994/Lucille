"""Exact decimal arithmetic for the SQLite Db2 emulation (`USE REAL SQL`).

SQLite computes `BAL - :AMT` in binary floating point: 9438.38 - 7588.91 is
1849.4699999999993, a cent short once a DECIMAL(15,2) column cuts it, and
`WHERE BAL - :AMT = 0` misses a balance that is paid off. Db2 computes
fixed-point numbers exactly.

A binary64 number gives back any decimal of 15 significant digits, which is
all a fixed-point column of the emulation holds, so the stored values are
sound and only the arithmetic is not. :func:`rewrite_arithmetic` turns every
`+`, `-`, `*` and `/` of a statement into a call of a function registered by
:func:`register_exact_arithmetic`, which reads each operand as the decimal it
stands for, computes with :mod:`decimal`, and hands back the nearest binary64
number (an integer when both operands are integers, as SQLite does). `SUM`
and `AVG` add up the same way.

The limit that remains: a result of more than 15 significant digits (a long
product) is rounded to the nearest binary64 number before a column cuts it.
"""

from __future__ import annotations

import math
import re
import sqlite3
import threading
from collections.abc import Callable
from dataclasses import dataclass
from decimal import ROUND_DOWN, ROUND_HALF_UP, Decimal, InvalidOperation, localcontext
from typing import Any

#: Significant digits a binary64 number gives back as the decimal that was
#: meant: past them is the noise of floating-point arithmetic.
FLOAT_DIGITS = 15

#: Digits of a Db2 DECIMAL at its widest; a quotient is cut there.
_DB2_DECIMAL_DIGITS = 31
_INT64_MIN = -(2**63)
_INT64_MAX = 2**63 - 1
#: Digits of the widest 64-bit integer. A whole number in text with more
#: (leading zeros apart) is read as a decimal and ends a float, as SQLite
#: reads it, and `int()` never meets thousands of digits.
_INT64_DIGITS = 19
#: A decimal whose exponent is past this is past binary64 too (1e308): it is
#: read as what it rounds to there, infinity or zero.
_FLOAT_EXPONENT = 400

ADD, SUB, MUL, DIV, DDIV = (
    "__LU_ADD",
    "__LU_SUB",
    "__LU_MUL",
    "__LU_DIV",
    "__LU_DDIV",
)


def float_decimal(value: float) -> Decimal:
    """The decimal a finite binary64 number stands for."""
    return Decimal(f"{value:.{FLOAT_DIGITS}g}")


# ---------------------------------------------------------------------------
# The functions SQLite calls
# ---------------------------------------------------------------------------

_NUMERIC_PREFIX_RE = re.compile(r"\s*([+-]?(?:\d+\.?\d*|\.\d+)(?:[eE][+-]?\d+)?)")
_WHOLE_RE = re.compile(r"[+-]?\d+")


def _number(value: Any) -> int | Decimal | float:
    """An operand as SQLite's arithmetic reads it, exactly: an integer, the
    decimal a float or a text stands for (text counts by its numeric
    prefix, else as 0), or a float that is not finite and so has no
    decimal to compute with."""
    if isinstance(value, int):
        return value
    if isinstance(value, float):
        return float_decimal(value) if math.isfinite(value) else value
    text = value.decode("latin-1") if isinstance(value, bytes) else str(value)
    prefix = _NUMERIC_PREFIX_RE.match(text)
    if prefix is None:
        return 0
    return _text_number(prefix.group(1))


def _text_number(numeral: str) -> int | Decimal | float:
    if _WHOLE_RE.fullmatch(numeral):
        digits = numeral.lstrip("+-").lstrip("0")
        if len(digits) <= _INT64_DIGITS:
            whole = -int(digits or "0") if numeral[0] == "-" else int(digits or "0")
            if _INT64_MIN <= whole <= _INT64_MAX:
                return whole
    try:
        number = Decimal(numeral)
    except InvalidOperation:  # an exponent past what Decimal itself holds
        number = None
    if number is None or abs(number.adjusted()) > _FLOAT_EXPONENT:
        # Infinity, or a zero that stays exact: only what is not finite
        # leaves decimal arithmetic.
        rounded = float(numeral)
        return rounded if math.isinf(rounded) else Decimal(0)
    return number


def _result(value: int | Decimal) -> int | float:
    """What SQLite is handed back: an integer that fits 64 bits stays one,
    anything else is the nearest binary64 number."""
    if isinstance(value, int) and _INT64_MIN <= value <= _INT64_MAX:
        return value
    return float(value) + 0.0  # -0.0 + 0.0 is 0.0


#: Per-thread flag set when a division by zero stops the statement: SQLite
#: reports only that a function raised, and the engine reads this to answer
#: SQLCODE -802. Cleared before every statement execution on the current thread.
_STATE = threading.local()


def clear_divide_error() -> None:
    """Clear the current thread's divide-by-zero error flag."""
    _STATE.divide_error = False


def take_divide_error() -> bool:
    """Whether the statement that just failed divided by zero (the flag is
    cleared)."""
    was = bool(getattr(_STATE, "divide_error", False))
    _STATE.divide_error = False
    return was


def _by_zero() -> ZeroDivisionError:
    _STATE.divide_error = True
    return ZeroDivisionError("division by zero")


def _divide(left: int | Decimal, right: int | Decimal) -> int | Decimal | None:
    """Db2's division; by zero it is an error, SQLCODE -802 (SQLite would
    answer null). Two integers divide to an integer, cut toward zero."""
    if right == 0:
        raise _by_zero()
    if isinstance(left, int) and isinstance(right, int):
        quotient = abs(left) // abs(right)
        return quotient if (left < 0) == (right < 0) else -quotient
    with localcontext() as ctx:
        ctx.prec = _DB2_DECIMAL_DIGITS
        ctx.rounding = ROUND_DOWN
        return Decimal(left) / Decimal(right)


def _decimal_divide(left: int | Decimal, right: int | Decimal) -> int | Decimal:
    """Db2 decimal division: always divides as Decimal even when both
    operands arrived as SQLite integers (e.g. a DECIMAL(p, 0) column)."""
    if right == 0:
        raise _by_zero()
    with localcontext() as ctx:
        ctx.prec = _DB2_DECIMAL_DIGITS
        ctx.rounding = ROUND_DOWN
        quotient = Decimal(left) / Decimal(right)
    if quotient == quotient.to_integral_value() and abs(quotient) > 10**FLOAT_DIGITS:
        whole = int(quotient)
        if _INT64_MIN <= whole <= _INT64_MAX:
            return whole
    return quotient


_EXACT: dict[str, Callable[[Any, Any], Any]] = {
    ADD: lambda left, right: left + right,
    SUB: lambda left, right: left - right,
    MUL: lambda left, right: left * right,
    DIV: _divide,
    DDIV: _decimal_divide,
}
_FLOAT: dict[str, Callable[[float, float], float]] = {
    ADD: lambda left, right: left + right,
    SUB: lambda left, right: left - right,
    MUL: lambda left, right: left * right,
    DIV: lambda left, right: _float_divide(left, right),
    DDIV: lambda left, right: _float_divide(left, right),
}


def _float_divide(left: float, right: float) -> float:
    if not right:
        raise _by_zero()
    return left / right


def exact_binary(name: str) -> Callable[[Any, Any], int | float | None]:
    """The function behind one arithmetic operator (`ADD`, `SUB`, `MUL` or
    `DIV`): null in is null out, as in SQL."""
    exact, inexact = _EXACT[name], _FLOAT[name]

    def compute(left: Any, right: Any) -> int | float | None:
        if left is None or right is None:
            return None
        first, second = _number(left), _number(right)
        if isinstance(first, float) or isinstance(second, float):
            # No decimal to compute with: SQLite's own answer.
            answer = inexact(float(first), float(second))
            return None if math.isnan(answer) else answer
        with localcontext() as ctx:
            ctx.prec = 4 * FLOAT_DIGITS  # a product of two operands is exact
            value = exact(first, second)
        return None if value is None else _result(value)

    return compute


class ExactSum:
    """`SUM`: the exact total of the non-null values, null over none."""

    def __init__(self) -> None:
        self.count = 0
        self.total: int | Decimal = 0
        self.not_finite: float | None = None  # infinities met, NaN once opposed

    def step(self, value: Any) -> None:
        if value is None:
            return
        self.count += 1
        number = _number(value)
        if isinstance(number, float):
            self.not_finite = (self.not_finite or 0.0) + number
            return
        with localcontext() as ctx:
            ctx.prec = 4 * FLOAT_DIGITS
            self.total = self.total + number

    def finalize(self) -> int | float | None:
        if not self.count:
            return None
        if self.not_finite is not None:
            # No finite total moves an infinity.
            return None if math.isnan(self.not_finite) else self.not_finite
        return _result(self.total)


class ExactAvg(ExactSum):
    """`AVG`: the exact total over the count, a float as SQLite's is."""

    def finalize(self) -> int | float | None:
        if not self.count or self.not_finite is not None:
            return super().finalize()
        return float(Decimal(self.total) / self.count) + 0.0


def _keeps_every_digit(number: Any, places: int) -> bool:
    """Rounding or cutting *number* at *places* decimals changes nothing:
    it has no more decimals than that (``ROUND(1.25, 100)`` is 1.25, where
    quantizing would need more digits than the context holds)."""
    exponent = Decimal(number).as_tuple().exponent
    return isinstance(exponent, int) and -exponent <= places


def exact_round(value: Any, places: Any = 0) -> int | float | None:
    """Db2's ``ROUND(x, n)`` of a decimal: half away from zero on the exact
    value (``ROUND(2.675, 2)`` is 2.68, where SQLite's binary round gives
    2.67). A negative *n* rounds left of the point. Null in, null out."""
    if value is None or places is None:
        return None
    number = _number(value)
    if isinstance(number, float):
        return number  # not finite: nothing to round
    digits = int(_number(places))
    if _keeps_every_digit(number, digits):
        return _result(number)
    with localcontext() as ctx:
        ctx.prec = 4 * FLOAT_DIGITS
        rounded = Decimal(number).quantize(Decimal(1).scaleb(-digits), ROUND_HALF_UP)
    if isinstance(number, int):
        return _result(int(rounded))
    return _result(rounded)


def exact_truncate(value: Any, places: Any = 0) -> int | float | None:
    """Db2's ``TRUNCATE(x, n)`` (``TRUNC``): *x* cut toward zero at *n*
    decimals, exactly."""
    if value is None or places is None:
        return None
    number = _number(value)
    if isinstance(number, float):
        return number
    digits = int(_number(places))
    if _keeps_every_digit(number, digits):
        return _result(number)
    with localcontext() as ctx:
        ctx.prec = 4 * FLOAT_DIGITS
        cut = Decimal(number).quantize(Decimal(1).scaleb(-digits), ROUND_DOWN)
    return _result(int(cut)) if isinstance(number, int) else _result(cut)


#: The large-integer (INTEGER) forms of the four operators: Db2 types an
#: operation on two SMALLINT / INTEGER values as INTEGER, and a result past
#: its range is an overflow, SQLCODE -802 (SQLite's 64-bit one is not).
INTEGER_FORMS = {name: f"{name}32" for name in (ADD, SUB, MUL, DIV)}
_INT32_MIN, _INT32_MAX = -(2**31), 2**31 - 1


def integer_binary(name: str) -> Callable[[Any, Any], int | float | None]:
    """`exact_binary`, with an INTEGER result's overflow an error (-802)."""
    compute = exact_binary(name)

    def checked(left: Any, right: Any) -> int | float | None:
        value = compute(left, right)
        if isinstance(value, int) and not _INT32_MIN <= value <= _INT32_MAX:
            _STATE.divide_error = True
            # not OverflowError: SQLite reports that as "string or blob too big"
            raise ValueError("arithmetic overflow: an INTEGER result")
        return value

    return checked


def register_exact_arithmetic(conn: sqlite3.Connection) -> None:
    """Register what :func:`rewrite_arithmetic` calls, exact `ROUND`, and
    exact `SUM` and `AVG` over SQLite's own."""
    for name in (ADD, SUB, MUL, DIV, DDIV):
        conn.create_function(name, 2, exact_binary(name), deterministic=True)
        if name in INTEGER_FORMS:
            conn.create_function(
                INTEGER_FORMS[name], 2, integer_binary(name), deterministic=True
            )
    conn.create_function("ROUND", 1, exact_round, deterministic=True)
    conn.create_function("ROUND", 2, exact_round, deterministic=True)
    for name in ("TRUNCATE", "TRUNC"):
        conn.create_function(name, 1, exact_truncate, deterministic=True)
        conn.create_function(name, 2, exact_truncate, deterministic=True)
    conn.create_aggregate("SUM", 1, ExactSum)  # type: ignore[arg-type]
    conn.create_aggregate("AVG", 1, ExactAvg)  # type: ignore[arg-type]


# ---------------------------------------------------------------------------
# Rewriting a statement's operators into those functions
# ---------------------------------------------------------------------------

_TOKEN_RE = re.compile(
    r"""(?P<lead>\s*)(?:
        (?P<num>(?:\d+\.?\d*|\.\d+)(?:[eE][+-]?\d+)?)
      | (?P<name>[A-Za-z_\#$@][A-Za-z0-9_\#$@]*|"(?:[^"]|"")*")
      | (?P<op>\|\||<>|<=|>=|!=|\^=|[-+*/(),.;=<>?])
    )""",
    re.VERBOSE,
)

#: Words that are not a value: an operator after one is a sign (`THEN -1`)
#: or a select-all (`SELECT *`), and a parenthesis after one is not a call
#: (`WHERE (A) - 1`). `LEFT` and `RIGHT` are functions before a parenthesis.
_KEYWORDS = frozenset(
    """
    ALL AND ANY AS ASC BETWEEN BY CASE CROSS DELETE DESC DISTINCT
    ELSE END ESCAPE EXCEPT EXISTS FROM FULL GROUP HAVING IN INNER INSERT
    INTERSECT INTO IS JOIN LEFT LIKE LIMIT NOT OFFSET ON OR ORDER OUTER RIGHT
    SELECT SET SOME THEN UNION UPDATE USING VALUES WHEN WHERE WITH
    """.split()
)
_CALLABLE_KEYWORDS = frozenset({"LEFT", "RIGHT"})
_ADDITIVE = {"+": ADD, "-": SUB}
_MULTIPLICATIVE = {"*": MUL, "/": DIV}
_DECIMAL_FUNCTIONS = frozenset({"DECIMAL", "DEC", DDIV})
_DECIMAL_PRESERVING_FUNCTIONS = frozenset(
    {
        "ABS",
        "COALESCE",
        "VALUE",
        "IFNULL",
        "NULLIF",
        "SUM",
        "MIN",
        "MAX",
        "ROUND",
        "TRUNCATE",
        "TRUNC",
        ADD,
        SUB,
        MUL,
    }
)

#: A parsed stretch: its text, the index of the token after it, and whether
#: the expression has DB2 DECIMAL type (so ``/`` emits ``__LU_DDIV``).
_Parsed = tuple[str, int, bool]


@dataclass(frozen=True)
class _Token:
    lead: str  # the whitespace before it, so untouched text comes back as written
    text: str
    kind: str  # "num", "name" or "op"

    @property
    def raw(self) -> str:
        return self.lead + self.text

    def is_op(self, *texts: str) -> bool:
        return self.kind == "op" and self.text in texts


def _tokenize(sql: str) -> tuple[list[_Token], str] | None:
    """The tokens of *sql* and its trailing whitespace, or None when it
    holds a character this reader does not know."""
    tokens: list[_Token] = []
    pos = 0
    while pos < len(sql):
        match = _TOKEN_RE.match(sql, pos)
        if match is None:
            rest = sql[pos:]
            return None if rest.strip() else (tokens, rest)
        kind = match.lastgroup or "op"
        tokens.append(_Token(match.group("lead"), match.group(kind), kind))
        pos = match.end()
    return tokens, ""


def _match_parentheses(tokens: list[_Token]) -> dict[int, int] | None:
    """Each opening parenthesis's closing one, or None when they do not pair."""
    pairs: dict[int, int] = {}
    stack: list[int] = []
    for index, token in enumerate(tokens):
        if token.is_op("("):
            stack.append(index)
        elif token.is_op(")"):
            if not stack:
                return None
            pairs[stack.pop()] = index
    return None if stack else pairs


def _call(function: str, left: str, right: str) -> str:
    lead = left[: len(left) - len(left.lstrip())]
    return f"{lead}{function}({left.strip()}, {right.strip()})"


def _unquote_name(text: str) -> str:
    if len(text) >= 2 and text[0] == '"' and text[-1] == '"':
        return text[1:-1].replace('""', '"').upper()
    return text.upper()


class _Rewriter:
    """Reads the arithmetic of one statement by precedence. It knows values
    (names, numbers, `?`, calls, parentheses, CASE) and the four operators;
    every other token passes through as written."""

    def __init__(
        self,
        tokens: list[_Token],
        pairs: dict[int, int],
        is_decimal_column: Callable[[str], bool] | None = None,
        scope_decimal_column: Callable[[str], Callable[[str], bool]] | None = None,
    ) -> None:
        self.tokens = tokens
        self.pairs = pairs
        self.is_decimal_column = is_decimal_column
        self.scope_decimal_column = scope_decimal_column

    def render(self, start: int, stop: int) -> str:
        text, _ = self._render_span(start, stop)
        return text

    def _render_span(self, start: int, stop: int) -> tuple[str, bool]:
        out: list[str] = []
        any_dec = False
        index = start
        while index < stop:
            parsed = self._additive(index, stop)
            if parsed is None:
                out.append(self.tokens[index].raw)
                index += 1
            else:
                out.append(parsed[0])
                any_dec = any_dec or parsed[2]
                index = parsed[1]
        return "".join(out), any_dec

    def _binary(
        self,
        index: int,
        stop: int,
        operators: dict[str, str],
        operand: Callable[[int, int], _Parsed | None],
    ) -> _Parsed | None:
        left = operand(index, stop)
        if left is None:
            return None
        text, index, is_dec = left
        while index < stop and self.tokens[index].is_op(*operators):
            op = self.tokens[index].text
            right = operand(index + 1, stop)
            if right is None:
                break  # `COUNT(*)`, `T.*`: no value follows
            pair_dec = is_dec or right[2]
            fn = DDIV if op == "/" and pair_dec else operators[op]
            text = _call(fn, text, right[0])
            is_dec = pair_dec
            index = right[1]
        return text, index, is_dec

    def _additive(self, index: int, stop: int) -> _Parsed | None:
        return self._binary(index, stop, _ADDITIVE, self._multiplicative)

    def _multiplicative(self, index: int, stop: int) -> _Parsed | None:
        return self._binary(index, stop, _MULTIPLICATIVE, self._concatenated)

    def _concatenated(self, index: int, stop: int) -> _Parsed | None:
        """`A || B` binds tighter than arithmetic, and a sign tighter still.
        One whose right side is no value is not read at all, so nothing
        around it is regrouped."""
        left = self._signed(index, stop)
        if left is None:
            return None
        text, index, is_dec = left
        while index < stop and self.tokens[index].is_op("||"):
            right = self._signed(index + 1, stop)
            if right is None:
                return None
            text += self.tokens[index].raw + right[0]
            is_dec = False
            index = right[1]
        return text, index, is_dec

    def _signed(self, index: int, stop: int) -> _Parsed | None:
        signs = ""
        while index < stop and self.tokens[index].is_op("+", "-"):
            signs += self.tokens[index].raw
            index += 1
        value = self._value(index, stop)
        if value is None:
            return None
        return signs + value[0], value[1], value[2]

    def _value(self, index: int, stop: int) -> _Parsed | None:
        if index >= stop:
            return None
        token = self.tokens[index]
        if token.kind == "num":
            is_dec = "." in token.text or "e" in token.text.lower()
            return token.raw, index + 1, is_dec
        if token.is_op("?"):
            return token.raw, index + 1, False
        if token.is_op("("):
            return self._group(index)
        if token.kind != "name":
            return None
        return self._name_value(token, index, stop)

    def _name_value(self, token: _Token, index: int, stop: int) -> _Parsed | None:
        word = token.text.upper()
        if word == "CASE":
            return self._case(index, stop)
        if word == "NULL":
            return token.raw, index + 1, False
        if word in _KEYWORDS and not self._is_call(word, index, stop):
            return None
        return self._reference(index, stop)

    def _is_call(self, word: str, index: int, stop: int) -> bool:
        return (
            word in _CALLABLE_KEYWORDS
            and index + 1 < stop
            and self.tokens[index + 1].is_op("(")
        )

    def _select_list_end(self, start: int, stop: int) -> int:
        """Index of the first depth-0 ``FROM`` inside a scalar subquery."""
        cursor = start + 1
        while cursor < stop:
            token = self.tokens[cursor]
            if token.is_op("("):
                cursor = self.pairs[cursor]
            elif token.kind == "name" and token.text.upper() == "FROM":
                return cursor
            cursor += 1
        return stop

    def _subquery_select_start(self, start: int, stop: int) -> int:
        """Index of the main depth-0 ``SELECT`` inside a ``WITH ... SELECT``
        subquery, or *start* when it already begins with ``SELECT``."""
        if self.tokens[start].text.upper() == "SELECT":
            return start
        cursor = start + 1
        while cursor < stop:
            token = self.tokens[cursor]
            if token.is_op("("):
                cursor = self.pairs[cursor]
            elif token.kind == "name" and token.text.upper() == "SELECT":
                return cursor
            cursor += 1
        return start

    def _render_subquery(self, start: int, close: int) -> tuple[str, bool]:
        prev = self.is_decimal_column
        if self.scope_decimal_column is not None:
            subquery_sql = "".join(t.raw for t in self.tokens[start:close])
            self.is_decimal_column = self.scope_decimal_column(subquery_sql)
        try:
            sel_start = self._subquery_select_start(start, close)
            prefix, _ = self._render_span(start, sel_start)
            select_end = self._select_list_end(sel_start, close)
            head, is_dec = self._render_span(sel_start, select_end)
            tail, _ = self._render_span(select_end, close)
            return prefix + head + tail, is_dec
        finally:
            self.is_decimal_column = prev

    def _group(self, index: int) -> _Parsed:
        close = self.pairs[index]
        start = index + 1
        if (
            start < close
            and self.tokens[start].kind == "name"
            and self.tokens[start].text.upper() in ("SELECT", "WITH")
        ):
            inner, is_dec = self._render_subquery(start, close)
        else:
            inner, is_dec = self._render_span(start, close)
        return (
            self.tokens[index].raw + inner + self.tokens[close].raw,
            close + 1,
            is_dec,
        )

    def _call_is_decimal(self, func_name: str, args_dec: bool) -> bool:
        fn = _unquote_name(func_name)
        if fn in _DECIMAL_FUNCTIONS:
            return True
        if fn in _DECIMAL_PRESERVING_FUNCTIONS:
            return args_dec
        return False

    def _reference(self, index: int, stop: int) -> _Parsed:
        """A name, qualified or not, with its arguments when it is a call."""
        parts = [self.tokens[index].text]
        text = self.tokens[index].raw
        index += 1
        while (
            index + 1 < stop
            and self.tokens[index].is_op(".")
            and self.tokens[index + 1].kind == "name"
        ):
            parts.append(self.tokens[index + 1].text)
            text += self.tokens[index].raw + self.tokens[index + 1].raw
            index += 2
        if index < stop and self.tokens[index].is_op("("):
            group, index, args_dec = self._group(index)
            return text + group, index, self._call_is_decimal(parts[-1], args_dec)
        ref = ".".join(_unquote_name(p) for p in parts)
        is_dec = bool(self.is_decimal_column and self.is_decimal_column(ref))
        return text, index, is_dec

    def _render_case_body(self, start: int, stop: int) -> tuple[str, bool]:
        out: list[str] = []
        any_dec = False
        in_branch = False
        index = start
        while index < stop:
            token = self.tokens[index]
            word = token.text.upper() if token.kind == "name" else ""
            if word == "WHEN":
                in_branch = False
            elif word in ("THEN", "ELSE"):
                in_branch = True
            parsed = self._additive(index, stop)
            if parsed is None:
                out.append(token.raw)
                index += 1
            else:
                out.append(parsed[0])
                if in_branch and parsed[2]:
                    any_dec = True
                index = parsed[1]
        return "".join(out), any_dec

    def _case(self, index: int, stop: int) -> _Parsed | None:
        """`CASE ... END` is one value; its branches are read in turn."""
        depth = 0
        cursor = index + 1
        while cursor < stop:
            token = self.tokens[cursor]
            if token.is_op("("):
                cursor = self.pairs[cursor]
            elif token.kind == "name" and token.text.upper() == "CASE":
                depth += 1
            elif token.kind == "name" and token.text.upper() == "END":
                if depth == 0:
                    inner, is_dec = self._render_case_body(index + 1, cursor)
                    return (
                        self.tokens[index].raw + inner + token.raw,
                        cursor + 1,
                        is_dec,
                    )
                depth -= 1
            cursor += 1
        return None


def is_decimal_expression(
    expr: str,
    *,
    is_decimal_column: Callable[[str], bool] | None = None,
    scope_decimal_column: Callable[[str], Callable[[str], bool]] | None = None,
) -> bool:
    """Whether *expr* evaluates to a DB2 DECIMAL value."""
    read = _tokenize(expr)
    if read is None:
        return False
    tokens, _ = read
    pairs = _match_parentheses(tokens)
    if pairs is None:
        return False
    try:
        _, is_dec = _Rewriter(
            tokens, pairs, is_decimal_column, scope_decimal_column
        )._render_span(0, len(tokens))
    except RecursionError:
        return False
    return is_dec


def rewrite_arithmetic(
    sql: str,
    *,
    is_decimal_column: Callable[[str], bool] | None = None,
    scope_decimal_column: Callable[[str], Callable[[str], bool]] | None = None,
) -> str:
    """*sql* with each `+`, `-`, `*` and `/` between two values as a call of
    its exact function, by SQL's precedence: `A - B * C` is
    `__LU_SUB(A, __LU_MUL(B, C))`. When *is_decimal_column* is given (or a
    decimal literal / `DECIMAL(...)` call is present), division with a decimal
    operand emits `__LU_DDIV` so `DECIMAL(p, 0)` values stored as SQLite
    integers perform decimal division while binary integers stay truncating.
    String literals must be masked and host variables already `?`. Text with
    no arithmetic comes back as it was, and so does a statement this reader
    cannot follow (SQLite then computes it in floating point, as before)."""
    if not any(char in sql for char in "+-*/"):
        return sql
    read = _tokenize(sql)
    if read is None:
        return sql
    tokens, trailing = read
    pairs = _match_parentheses(tokens)
    if pairs is None:
        return sql
    try:
        return (
            _Rewriter(tokens, pairs, is_decimal_column, scope_decimal_column).render(
                0, len(tokens)
            )
            + trailing
        )
    except RecursionError:
        return sql  # nested too deep to follow: SQLite's to accept or refuse


_QUOTE_RE = re.compile(r"'(?:[^']|'')*'")
_INTEGER_AGGREGATES = frozenset({"SUM", "MIN", "MAX", "ABS"})


class _IntegerTyper:
    """Finds the operator calls of rewritten SQL whose operands are both
    of an integer type Db2 computes as INTEGER: a SMALLINT / INTEGER column,
    an integer constant that fits 32 bits, SUM / MIN / MAX of one, or such
    an operation itself."""

    def __init__(
        self, tokens: list[_Token], pairs: dict[int, int], columns: frozenset[str]
    ) -> None:
        self.tokens = tokens
        self.pairs = pairs
        self.columns = columns
        self.renamed: set[int] = set()
        self.memo: dict[tuple[int, int], bool] = {}

    def typed(self, start: int, stop: int) -> bool:
        key = (start, stop)
        if key not in self.memo:
            self.memo[key] = self._typed(start, stop)
        return self.memo[key]

    def _typed(self, start: int, stop: int) -> bool:
        tokens = self.tokens
        while start < stop and tokens[start].is_op("+", "-"):
            start += 1
        if start >= stop:
            return False
        first = tokens[start]
        if stop - start == 1:
            if first.kind == "num":
                return _WHOLE_RE.fullmatch(first.text) is not None and (
                    _INT32_MIN <= int(first.text) <= _INT32_MAX
                )
            return (
                first.kind == "name" and first.text.strip('"').upper() in self.columns
            )
        if first.is_op("(") and self.pairs.get(start) == stop - 1:
            return self.typed(start + 1, stop - 1)
        if first.kind == "name" and tokens[start + 1].is_op("("):
            if self.pairs.get(start + 1) != stop - 1:
                return False
            return self.call(start)
        if all(t.kind == "name" or t.is_op(".") for t in tokens[start:stop]):
            return tokens[stop - 1].text.strip('"').upper() in self.columns
        return False

    def call(self, index: int) -> bool:
        name = self.tokens[index].text.upper()
        close = self.pairs[index + 1]
        args = self._arguments(index + 2, close)
        if name in INTEGER_FORMS:
            typed = len(args) == 2 and all(self.typed(a, b) for a, b in args)
            if typed:
                self.renamed.add(index)
            return typed
        if name in _INTEGER_AGGREGATES:
            return len(args) == 1 and self.typed(*args[0])
        return False

    def _arguments(self, start: int, stop: int) -> list[tuple[int, int]]:
        args: list[tuple[int, int]] = []
        begin = index = start
        while index < stop:
            token = self.tokens[index]
            if token.is_op("("):
                index = self.pairs[index]
            elif token.is_op(","):
                args.append((begin, index))
                begin = index + 1
            index += 1
        args.append((begin, stop))
        return args


def _derives_columns(tokens: list[Any]) -> bool:
    """A ``WITH`` clause, or a ``FROM`` / ``JOIN`` / ``,`` followed by a
    parenthesised SELECT: the statement defines columns of its own."""
    if tokens and tokens[0].kind == "name" and tokens[0].text.upper() == "WITH":
        return True
    for i, token in enumerate(tokens[:-2]):
        if (
            (token.kind == "name" and token.text.upper() in ("FROM", "JOIN"))
            or token.is_op(",")
        ) and tokens[i + 1].is_op("("):
            nxt = tokens[i + 2]
            if nxt.kind == "name" and nxt.text.upper() in ("SELECT", "WITH"):
                return True
    return False


def derives_columns(sql: str) -> bool:
    """Whether *sql* defines columns of its own (a ``WITH`` clause, a
    derived table ``FROM (SELECT ...)``): a name it uses may stand for one
    of those, not the physical column of that name."""
    read = _tokenize(_QUOTE_RE.sub("__LU_Q0__", sql))
    return read is not None and _derives_columns(read[0])


def mark_integer_arithmetic(sql: str, columns: frozenset[str]) -> str:
    """*sql*, rewritten by :func:`rewrite_arithmetic`, with each operation
    on two INTEGER-typed values (*columns*: the SMALLINT / INTEGER column
    names) calling its :data:`INTEGER_FORMS` function, so its overflow is
    SQLCODE -802 as in Db2."""
    if "__LU_" not in sql:
        return sql
    quoted: list[str] = []

    def hide(match: re.Match[str]) -> str:
        quoted.append(match.group(0))
        return f"__LU_Q{len(quoted) - 1}__"

    masked = _QUOTE_RE.sub(hide, sql)
    read = _tokenize(masked)
    if read is None:
        return sql
    tokens, trailing = read
    pairs = _match_parentheses(tokens)
    if pairs is None:
        return sql
    if _derives_columns(tokens):
        # a derived table or CTE names its own columns (``BIG CNT``, ``BIG
        # AS CNT``): which physical column a name stands for is not proven,
        # so its arithmetic stays exact
        return sql
    # a name the statement itself gives (``BIG AS CNT`` in a derived
    # table, a CTE column) is not proven to be the INTEGER column of that
    # name: its arithmetic stays exact
    renamed = {
        tokens[i + 1].text.strip('"').upper()
        for i, t in enumerate(tokens[:-1])
        if t.kind == "name" and t.text.upper() == "AS" and tokens[i + 1].kind == "name"
    }
    typer = _IntegerTyper(tokens, pairs, columns - renamed)
    try:
        for index, token in enumerate(tokens):
            if (
                token.kind == "name"
                and token.text.upper() in INTEGER_FORMS
                and index + 1 < len(tokens)
                and tokens[index + 1].is_op("(")
            ):
                typer.call(index)
    except (RecursionError, KeyError, IndexError):
        return sql
    if not typer.renamed:
        return sql
    out = "".join(
        t.lead + INTEGER_FORMS[t.text.upper()] if i in typer.renamed else t.raw
        for i, t in enumerate(tokens)
    )
    out += trailing
    return re.sub(r"__LU_Q(\d+)__", lambda m: quoted[int(m.group(1))], out)
