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
from collections.abc import Callable
from decimal import ROUND_DOWN, Decimal, InvalidOperation
from typing import Any

_UNITS = {
    "YEAR": "YEAR",
    "MONTH": "MONTH",
    "DAY": "DAY",
    "HOUR": "HOUR",
    "MINUTE": "MINUTE",
    "SECOND": "SECOND",
    "MICROSECOND": "MICROSECOND",
}
_DURATION_RE = re.compile(
    r"(?P<op>[+-])\s*(?P<n>\d+(?:\.\d+)?|\?|\([^()]*\))\s+"
    r"(?P<unit>YEAR|MONTH|DAY|HOUR|MINUTE|SECOND|MICROSECOND)S?\b(?!\s*\()",
    re.IGNORECASE,
)
_OPERAND_CHARS = set(
    'ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz0123456789_.$#@"?'
)
_CONCAT_RE = re.compile(r"\bCONCAT\b(?!\s*\()", re.IGNORECASE)
_CHAR_FORMAT_RE = re.compile(
    r"(?P<head>\bCHAR\s*\((?:[^(),]|\([^()]*\))+,\s*)(?P<fmt>ISO|USA|EUR|JIS|LOCAL)"
    r"(?P<tail>\s*\))",
    re.IGNORECASE,
)
_FOR_UPDATE_RE = re.compile(r"\bFOR\s+UPDATE\b(?:\s+OF\s+.*)?$", re.IGNORECASE)
_DIGITS_RE = re.compile(
    r"\bDIGITS\s*\(\s*(?P<arg>:?[A-Za-z][A-Za-z0-9_-]*(?:\.[A-Za-z][A-Za-z0-9_-]*)?)\s*\)",
    re.IGNORECASE,
)


def _literal(text: str, literals: list[str]) -> str:
    literals.append("'" + text.replace("'", "''") + "'")
    return f"__LU_STR_{len(literals) - 1}__"


def _operand_start(text: str, end: int) -> int:
    """Where the operand that ends at *end* (spaces before it skipped)
    starts: a name, a host variable's ``?``, a literal's mask, or a call or
    parenthesised group with the name before it."""
    while end > 0 and text[end - 1] == " ":
        end -= 1
    start = end
    if start > 0 and text[start - 1] == ")":
        depth = 0
        while start > 0:
            start -= 1
            if text[start] == ")":
                depth += 1
            elif text[start] == "(":
                depth -= 1
                if depth == 0:
                    break
        start = _function_name_start(text, start)
    while start > 0 and text[start - 1] in _OPERAND_CHARS:
        start -= 1
    return start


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


def rewrite_durations(masked: str, literals: list[str]) -> str:
    """Each ``left [+-] n UNIT(S)`` as ``__LU_ADD_DURATION(left, [+-]n,
    'UNIT')``, left to right, so ``D + 1 MONTH - 2 DAYS`` nests."""
    while (m := _DURATION_RE.search(masked)) is not None:
        start = _operand_start(masked, m.start())
        left = masked[start : m.start()].strip()
        if not left:
            break  # a leading sign with nothing to add it to
        unit = _literal(_UNITS[m.group("unit").upper()], literals)
        call = f"__LU_ADD_DURATION({left}, {m.group('op')}{m.group('n')}, {unit})"
        masked = masked[:start] + call + masked[m.end() :]
    return masked


_CAST_START_RE = re.compile(r"\bCAST\s*\(", re.IGNORECASE)
_AS_DECIMAL_RE = re.compile(
    r"^(?P<arg>.+?)\s+AS\s+(?:DECIMAL|DEC|NUMERIC)\s*"
    r"\(\s*(?P<p>\d+)\s*(?:,\s*(?P<s>\d+)\s*)?\)\s*$",
    re.IGNORECASE | re.DOTALL,
)


def _closing(text: str, open_at: int) -> int:
    """The index of the parenthesis closing the one at *open_at*, or -1."""
    depth = 0
    for at in range(open_at, len(text)):
        if text[at] == "(":
            depth += 1
        elif text[at] == ")":
            depth -= 1
            if depth == 0:
                return at
    return -1


def _rewrite_cast_decimal(masked: str) -> str:
    """Each ``CAST(x AS DECIMAL(p, s))`` as ``DECIMAL(x, p, s)``, which cuts
    the decimals past s; *x* may hold parentheses of its own
    (``CAST(TRUNCATE(A, 3) AS DECIMAL(5, 2))``), and casts nest."""
    start = 0
    while (m := _CAST_START_RE.search(masked, start)) is not None:
        close = _closing(masked, m.end() - 1)
        if close < 0:
            break
        inner = _rewrite_cast_decimal(masked[m.end() : close])
        target = _AS_DECIMAL_RE.match(inner.strip())
        if target is None:
            masked = masked[: m.end()] + inner + masked[close:]
            # the inner casts are done: resume past this one's ")"
            start = m.end() + len(inner) + 1
            continue
        call = (
            f"DECIMAL({target.group('arg')}, {target.group('p')}, "
            f"{target.group('s') or 0})"
        )
        masked = masked[: m.start()] + call + masked[close + 1 :]
        start = m.start() + len(call)
    return masked


def rewrite_syntax(masked: str, literals: list[str]) -> str:
    """DB2 forms SQLite does not parse: infix CONCAT, CHAR's format word,
    a trailing FOR UPDATE [OF ...], and DIGITS of a name (which is given
    the name, so the function finds its precision)."""
    masked = _FOR_UPDATE_RE.sub("", masked).rstrip()
    masked = _CONCAT_RE.sub("||", masked)
    # CAST(x AS DECIMAL(p, s)) cuts the decimals past s, as DECIMAL() does
    masked = _rewrite_cast_decimal(masked)
    masked = _CHAR_FORMAT_RE.sub(
        lambda m: (
            m.group("head")
            + _literal(m.group("fmt").upper(), literals)
            + m.group("tail")
        ),
        masked,
    )
    return _DIGITS_RE.sub(
        lambda m: (
            f"__LU_DIGITS({m.group('arg')}, "
            f"{_literal(m.group('arg').upper(), literals)})"
        ),
        masked,
    )


# -- values ------------------------------------------------------------------

_DATE_RE = re.compile(r"^(\d{4})-(\d{2})-(\d{2})$")
_TS_RE = re.compile(
    r"^(\d{4})-(\d{2})-(\d{2})[- T](\d{2})[.:](\d{2})[.:](\d{2})(?:[.,](\d{1,6}))?$"
)
_TIME_RE = re.compile(r"^(\d{2})[.:](\d{2})[.:](\d{2})$")


def _parse(value: Any) -> tuple[str, _dt.datetime] | None:
    """(kind, value) of a DB2 date, timestamp or time: its ISO text, a USA
    (``MM/DD/YYYY``) or EUR (``DD.MM.YYYY``) date, a USA (``01:45 PM``) or
    JIS (``13:45:00``) time, as Db2 takes each wherever one is expected."""
    if value is None:
        return None
    text = str(value).strip()
    try:
        other = _other_shape(text)
    except ValueError:
        return None
    if other is not None:
        return other
    if m := _DATE_RE.match(text):
        return "date", _dt.datetime(int(m[1]), int(m[2]), int(m[3]))
    if m := _TS_RE.match(text):
        micro = int((m[7] or "0").ljust(6, "0"))
        year, month, day, hour, minute, second = (int(m[i]) for i in range(1, 7))
        return "timestamp", _dt.datetime(year, month, day, hour, minute, second, micro)
    if m := _TIME_RE.match(text):
        return "time", _dt.datetime(2000, 1, 1, int(m[1]), int(m[2]), int(m[3]))
    return None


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


def _render(kind: str, value: _dt.datetime) -> str:
    if kind == "date":
        return value.strftime("%Y-%m-%d")
    if kind == "time":
        return value.strftime("%H.%M.%S")
    return value.strftime("%Y-%m-%d-%H.%M.%S.%f")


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


def add_duration(value: Any, amount: Any, unit: Any) -> str | None:
    """*value* (a date, timestamp or time) plus *amount* of *unit*."""
    parsed = _parse(value)
    if parsed is None or amount is None:
        return None
    kind, moment = parsed
    try:
        count = int(Decimal(str(amount)).to_integral_value(rounding=ROUND_DOWN))
    except InvalidOperation:
        return None
    name = str(unit).upper()
    if name == "YEAR":
        moment = _add_months(moment, 12 * count)
    elif name == "MONTH":
        moment = _add_months(moment, count)
    elif kind == "time":
        moment += (_STEP[name] * count) % _dt.timedelta(days=1)
    else:
        moment += _STEP[name] * count
    return _render(kind, moment)


def _part(attribute: str) -> Callable[[Any], int | None]:
    def get(value: Any) -> int | None:
        parsed = _parse(value)
        return None if parsed is None else int(getattr(parsed[1], attribute))

    return get


def days(value: Any) -> int | None:
    """DAYS: 1 for 0001-01-01."""
    parsed = _parse(value)
    return None if parsed is None else parsed[1].toordinal()


def date(value: Any) -> str | None:
    if isinstance(value, int):
        return _dt.date.fromordinal(value).strftime("%Y-%m-%d")
    parsed = _parse(value)
    return None if parsed is None else parsed[1].strftime("%Y-%m-%d")


def timestamp(*args: Any) -> str | None:
    """TIMESTAMP(ts), TIMESTAMP(date) or TIMESTAMP(date, time)."""
    parsed = _parse(args[0]) if args else None
    if parsed is None:
        return None
    moment = parsed[1]
    if len(args) > 1 and (clock := _parse(args[1])) is not None:
        moment = moment.replace(
            hour=clock[1].hour, minute=clock[1].minute, second=clock[1].second
        )
    return _render("timestamp", moment)


_DATE_FORMATS = {
    "ISO": "%Y-%m-%d",
    "JIS": "%Y-%m-%d",
    "USA": "%m/%d/%Y",
    "EUR": "%d.%m.%Y",
}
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
    parsed = _parse(value)
    if parsed is None:
        return str(value)
    kind, moment = parsed
    if kind == "time":
        return moment.strftime(_TIME_FORMATS.get(name, "%H.%M.%S"))
    if kind == "timestamp":
        return _render(kind, moment)
    return moment.strftime(_DATE_FORMATS.get(name, "%Y-%m-%d"))


#: Set when DECIMAL(x, p, s) gets an *x* with more whole digits than
#: ``p - s``: SQLite reports only that a function raised, and the engine
#: reads this to answer SQLCODE -406. One flag: SQLite calls functions on
#: the thread that runs the statement, one statement at a time.
_RANGE_ERROR = [False]


def take_range_error() -> bool:
    """Whether the statement that just failed was a DECIMAL range error
    (the flag is cleared)."""
    was = _RANGE_ERROR[0]
    _RANGE_ERROR[0] = False
    return was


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
    parsed = _parse(value)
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
        _RANGE_ERROR[0] = True
        raise ValueError(f"DECIMAL: {value} does not fit ({precision},{scale})")
    try:
        cut = number.quantize(Decimal(1).scaleb(-scale_i), rounding=ROUND_DOWN)
    except InvalidOperation:
        _RANGE_ERROR[0] = True
        raise ValueError(
            f"DECIMAL: {value} does not fit ({precision},{scale})"
        ) from None
    whole = abs(int(cut))
    if whole and len(str(whole)) > prec_i - scale_i:
        _RANGE_ERROR[0] = True
        raise ValueError(f"DECIMAL: {value} does not fit ({precision},{scale})")
    return int(cut) if scale_i == 0 else float(cut)


def digits(value: Any, precision: int, scale: int) -> str | None:
    """DIGITS: the absolute value's digits, *scale* decimals included, with
    leading zeros up to *precision* (``00042`` for 42 in a DECIMAL(5,0))."""
    if value is None:
        return None
    try:
        number = abs(Decimal(str(value).strip()))
    except InvalidOperation:
        return re.sub(r"[^0-9]", "", str(value))
    shown = number.quantize(Decimal(1).scaleb(-scale), rounding=ROUND_DOWN)
    text = format(shown, "f").replace(".", "")
    return text.zfill(precision)


def time(value: Any) -> str | None:
    """TIME(x): the time of a timestamp or time, in Db2's ``HH.MM.SS``."""
    parsed = _parse(value)
    return None if parsed is None else parsed[1].strftime("%H.%M.%S")


def dayofweek(value: Any) -> int | None:
    """DAYOFWEEK: 1 for Sunday to 7 for Saturday."""
    parsed = _parse(value)
    return None if parsed is None else parsed[1].isoweekday() % 7 + 1


def last_day(value: Any) -> str | None:
    """LAST_DAY: the last day of the date's month; a timestamp keeps its
    time of day (the mock holds every column as text, so a timestamp is
    told by its shape)."""
    parsed = _parse(value)
    if parsed is None:
        return None
    kind, moment = parsed
    last = moment.replace(day=calendar.monthrange(moment.year, moment.month)[1])
    if kind == "timestamp":
        return last.strftime("%Y-%m-%d-%H.%M.%S.%f")
    return last.strftime("%Y-%m-%d")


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
        codes = text.encode("latin-1", errors="replace").translate(_EBCDIC_BYTES)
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
    data = str(value).encode("latin-1", errors="replace").translate(_EBCDIC_BYTES)
    return data.hex().upper()


def _ebcdic_bytes() -> bytes:
    """Latin-1 to EBCDIC (code page 037), HIGH-VALUES (U+00FF) kept X'FF'."""
    table = bytearray(bytes(range(256)).decode("latin-1").encode("cp037"))
    table[0x9F], table[0xFF] = table[0xFF], table[0x9F]
    return bytes(table)


_EBCDIC_BYTES = _ebcdic_bytes()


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
    parsed = _parse(value)
    if parsed is None or form is None:
        return None
    text, out = str(form).upper(), []
    while text:
        for element, code in _FORMAT_ELEMENTS:
            if text.startswith(element):
                out.append(code)
                text = text[len(element) :]
                break
        else:
            out.append(text[0].replace("%", "%%"))
            text = text[1:]
    return parsed[1].strftime("".join(out))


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
