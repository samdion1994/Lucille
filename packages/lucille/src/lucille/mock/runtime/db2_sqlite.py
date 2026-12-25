"""SQLite-backed DB2 emulator for `USE REAL SQL` (`lucille.mock.runtime`).

Loads DB2 DDL parsed by :func:`lucille.defs.api.parse_ddl` into an isolated
stdlib ``sqlite3`` database (zero external dependencies), translates a
documented DB2 SQL core to SQLite with authentic ``SQLCODE`` / ``SQLERRD(3)``
/ null-indicator semantics, and plugs directly into the Phase 2 runtime broker
via :class:`Db2SqliteBrokerHandler`.

Fail-honest posture: :func:`validate_db2_sql` rejects untranslatable DB2
constructs (stored procedures, MERGE, XML functions, dynamic SQL, OLAP window
clauses, scrollable cursors, positioned ``WHERE CURRENT OF``) at ``lu mock
lint`` time so users can override just that single statement with ``MOCK SQL``
while keeping the rest of the program on real SQLite.
"""

from __future__ import annotations

import csv
import dataclasses
import datetime as _dt
import json
import math
import re
import sqlite3
import sys
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass, field
from decimal import ROUND_DOWN, ROUND_HALF_EVEN, Decimal, localcontext
from pathlib import Path
from types import TracebackType
from typing import Any, Self

from lucille.defs.api import SYSTEM_DEFAULT, DdlColumn, DdlTable, parse_ddl
from lucille.mock.runtime._ebcdic import EBCDIC_TABLE
from lucille.mock.runtime.broker import BrokerRequest, BrokerResponse
from lucille.mock.runtime.db2_exact import (
    FLOAT_DIGITS,
    clear_divide_error,
    derives_columns,
    float_decimal,
    is_decimal_expression,
    mark_integer_arithmetic,
    register_exact_arithmetic,
    rewrite_arithmetic,
    take_divide_error,
)
from lucille.mock.runtime.db2_functions import (
    clear_datetime_error,
    clear_duration_error,
    clear_range_error,
    count_unquoted_params,
    digits,
    digits_text,
    is_datetime_expression,
    is_datetime_text,
    register_date_functions,
    rewrite_durations,
    rewrite_syntax,
    strip_for_update,
    take_datetime_error,
    take_duration_error,
    take_range_error,
    text_decimal_items,
    to_iso,
)
from lucille.mock.runtime.executor import fixed_now

#: Documented DB2 SQLCODE constants emulated by :class:`Db2SqliteEngine`.
SQLCODE_OK = 0
SQLCODE_NOT_FOUND = 100
SQLCODE_NO_SUCH_TABLE = -204
SQLCODE_NO_SUCH_COLUMN = -206
SQLCODE_DATETIME_INVALID = -181
SQLCODE_DATETIME_ARITHMETIC = -182
SQLCODE_HOST_VALUE_TOO_LARGE = -302
SQLCODE_OUT_OF_RANGE = -304
SQLCODE_NULL_WITHOUT_INDICATOR = -305
SQLCODE_STRING_TOO_LONG = -404
SQLCODE_NUMERIC_RANGE = -406
SQLCODE_NOT_NULL = -407
SQLCODE_CURSOR_NOT_OPEN = -501
SQLCODE_CURSOR_ALREADY_OPEN = -502
SQLCODE_CURSOR_NOT_DECLARED = -504
SQLCODE_FK_VIOLATION = -530
SQLCODE_FK_DELETE_VIOLATION = -532
SQLCODE_DIVIDE_BY_ZERO = -802
SQLCODE_DUPLICATE_KEY = -803
SQLCODE_CARDINALITY = -811
SQLCODE_UNTRANSLATABLE = -901

#: The SQLSTATE Db2 pairs with each SQLCODE the engine returns.
SQLSTATE_BY_SQLCODE: dict[int, str] = {
    SQLCODE_OK: "00000",
    SQLCODE_NOT_FOUND: "02000",
    SQLCODE_NO_SUCH_TABLE: "42704",
    SQLCODE_NO_SUCH_COLUMN: "42703",
    SQLCODE_OUT_OF_RANGE: "22003",
    SQLCODE_NULL_WITHOUT_INDICATOR: "22002",
    SQLCODE_NUMERIC_RANGE: "22003",
    SQLCODE_NOT_NULL: "23502",
    SQLCODE_CURSOR_NOT_OPEN: "24501",
    SQLCODE_CURSOR_ALREADY_OPEN: "24502",
    SQLCODE_CURSOR_NOT_DECLARED: "34000",
    SQLCODE_FK_VIOLATION: "23503",
    SQLCODE_FK_DELETE_VIOLATION: "23504",
    SQLCODE_DIVIDE_BY_ZERO: "22012",
    SQLCODE_DUPLICATE_KEY: "23505",
    SQLCODE_CARDINALITY: "21000",
    SQLCODE_UNTRANSLATABLE: "58004",
    SQLCODE_DATETIME_INVALID: "22007",
    SQLCODE_DATETIME_ARITHMETIC: "42816",
    SQLCODE_HOST_VALUE_TOO_LARGE: "22001",
    SQLCODE_STRING_TOO_LONG: "22001",
}

_SUPPORTED_VERBS = frozenset(
    {
        "SELECT",
        "INSERT",
        "UPDATE",
        "DELETE",
        "DECLARE",
        "OPEN",
        "FETCH",
        "CLOSE",
        "COMMIT",
        "ROLLBACK",
        "VALUES",
        "SET",
        "WITH",
    }
)
_CTE_MAIN_VERBS = frozenset({"SELECT", "INSERT", "UPDATE", "DELETE"})

_DECLARATIVE_PATTERNS: tuple[re.Pattern[str], ...] = (
    re.compile(r"^INCLUDE\b", re.IGNORECASE),
    re.compile(r"^(?:BEGIN|END)\s+DECLARE\s+SECTION\b", re.IGNORECASE),
    re.compile(r"^DECLARE\s+\S+\s+TABLE\b", re.IGNORECASE),
    re.compile(r"^WHENEVER\b", re.IGNORECASE),
)

_FORBIDDEN_CONSTRUCTS: tuple[tuple[re.Pattern[str], str], ...] = (
    (re.compile(r"^CALL\b", re.IGNORECASE), "DB2 stored procedure CALL"),
    (re.compile(r"^MERGE\b", re.IGNORECASE), "DB2 MERGE INTO"),
    (
        re.compile(r"^(?:PREPARE|EXECUTE|DESCRIBE|ALLOCATE)\b", re.IGNORECASE),
        "dynamic SQL (PREPARE/EXECUTE/DESCRIBE)",
    ),
    (
        re.compile(
            r"^(?:CONNECT|SET\s+CURRENT|SET\s+CONNECTION|RELEASE|LOCK\s+TABLE)\b",
            re.IGNORECASE,
        ),
        "DB2 connection/session control statement",
    ),
    (
        # A partial rollback keeps the work done before the savepoint; run
        # as a plain ROLLBACK it would silently undo all of it.
        re.compile(r"^ROLLBACK\s+(?:WORK\s+)?TO\b", re.IGNORECASE),
        "ROLLBACK TO SAVEPOINT",
    ),
    (
        re.compile(r"^FETCH\b(?:(?!\bINTO\b).)*\bROWSET\b", re.IGNORECASE | re.DOTALL),
        "multi-row FETCH (ROWSET)",
    ),
    (
        re.compile(r"^DECLARE\s+GLOBAL\s+TEMPORARY\s+TABLE\b", re.IGNORECASE),
        "DECLARE GLOBAL TEMPORARY TABLE",
    ),
    (
        re.compile(
            r"\b(?:XMLQUERY|XMLELEMENT|XMLTABLE|XMLPARSE|XMLSERIALIZE|XMLAGG)\b",
            re.IGNORECASE,
        ),
        "DB2 pureXML function",
    ),
    (
        re.compile(r"\b(?:ROLLUP|CUBE|GROUPING\s+SETS)\s*\(", re.IGNORECASE),
        "DB2 OLAP grouping clause",
    ),
    (re.compile(r"\bOVER\s*\(", re.IGNORECASE), "DB2 OLAP window clause (OVER)"),
    (
        re.compile(r"\b(?:CONNECT\s+BY|LATERAL)\b", re.IGNORECASE),
        "DB2 hierarchical/lateral query clause",
    ),
    (
        re.compile(r"\bWHERE\s+CURRENT\s+OF\b", re.IGNORECASE),
        "positioned cursor DML (WHERE CURRENT OF)",
    ),
    (
        re.compile(
            r"^FETCH\s+(?:PRIOR|FIRST|LAST|ABSOLUTE|RELATIVE|SENSITIVE|INSENSITIVE)\b",
            re.IGNORECASE,
        ),
        "scrollable cursor FETCH",
    ),
)

_STRING_LIT_RE = re.compile(r"'(?:[^']|'')*'")
_MASK_RE = re.compile(r"__LU_STR_(\d+)__")
_QUOTED_IDENT_RE = re.compile(r'"(?:[^"]|"")*"')
_QIDENT_MASK_RE = re.compile(r"__LU_QIDENT_(\d+)__")
_HOST_VAR_RE = re.compile(
    r":(?P<var>[A-Za-z][A-Za-z0-9_-]*(?:\.[A-Za-z][A-Za-z0-9_-]*)?(?:\(\d+\))?)"
    r"(?:\s*(?:INDICATOR\s+)?:\s*(?P<ind>[A-Za-z][A-Za-z0-9_-]*"
    r"(?:\.[A-Za-z][A-Za-z0-9_-]*)?(?:\(\d+\))?))?",
    re.IGNORECASE,
)
#: The INTO list of a SELECT / FETCH / VALUES INTO, up to FROM or the end.
_INTO_LIST_RE = re.compile(
    r"(\bINTO\s+)(:.*?)(?=\s+FROM\b|\s*$)", re.IGNORECASE | re.DOTALL
)


def expand_host_structures(
    sql: str,
    groups: Mapping[str, Sequence[str]],
    occurs: Mapping[str, int],
    varchars: Mapping[str, Any] = {},  # noqa: B006 - read only
) -> str:
    """*sql* with each host structure of its INTO list (and of an INSERT's
    ``VALUES`` list) written out as its
    elementary items, as Db2 reads it: ``INTO :DCLCUST :IND-ARR`` becomes
    ``INTO :DCLCUST.ID :IND(1), :DCLCUST.NAME :IND(2), ...`` (*groups*:
    group -> its children in order; *occurs*: item -> its OCCURS count; an
    indicator array is a group of one OCCURS item, or that item itself).
    A VARCHAR (*varchars*) is one host variable, not a structure. A
    subgroup is written out as its own elementary items (Db2 reads a
    nested structure that way), and the INTO list is found with string
    literals masked, so an ``INTO`` inside one is left alone."""
    masked, literals = _mask_string_literals(sql)
    spans = []
    if (match := _INTO_LIST_RE.search(masked)) is not None:
        spans.append((match.start(2), match.end(2)))
    if (values := _values_list_span(masked)) is not None:
        spans.append(values)
    changed = False
    # from the end, so an earlier span's offsets still hold
    for start, end in sorted(spans, reverse=True):
        entries = _expanded_entries(masked[start:end], groups, occurs, varchars)
        if entries is not None:
            masked = masked[:start] + ", ".join(entries) + masked[end:]
            changed = True
    return _unmask_string_literals(masked, literals) if changed else sql


_VALUES_RE = re.compile(r"\bVALUES\s*\(", re.IGNORECASE)


def _values_list_span(masked: str) -> tuple[int, int] | None:
    """Where an INSERT's ``VALUES (...)`` list sits (inside its parentheses),
    when every entry is a host variable: ``VALUES (:DCLCUST)`` is the
    structure's items, as Db2 reads it."""
    m = _VALUES_RE.search(masked)
    if m is None or not masked.lstrip().upper().startswith("INSERT"):
        return None
    depth = 0
    for index in range(m.end(), len(masked)):
        char = masked[index]
        if char == "(":
            depth += 1
        elif char == ")":
            if depth == 0:
                inner = masked[m.end() : index]
                return (m.end(), index) if inner.strip().startswith(":") else None
            depth -= 1
    return None


def _expanded_entries(
    segment: str,
    groups: Mapping[str, Sequence[str]],
    occurs: Mapping[str, int],
    varchars: Mapping[str, Any],
) -> list[str] | None:
    """*segment*'s host variables with each structure written out (see
    :func:`expand_host_structures`); ``None`` when it names none, or holds
    anything but host variables."""
    targets = list(_HOST_VAR_RE.finditer(segment))
    rest = _HOST_VAR_RE.sub("", segment).replace(",", "").strip()
    if not targets or rest:
        return None
    entries: list[str] = []
    changed = False
    for target in targets:
        var = target.group("var").upper()
        ind = (target.group("ind") or "").upper()
        bare = var.rpartition(".")[2]
        members = groups.get(bare)
        if not members or "(" in var or bare in varchars or var in varchars:
            entries.append(f":{var}" + (f" :{ind}" if ind else ""))
            continue
        changed = True
        leaves = _elementary_items(bare, groups, varchars)
        indicators = _indicator_elements(ind, groups, occurs, len(leaves))
        for pos, (parent, member) in enumerate(leaves):
            entry = f":{parent}.{member}"
            if indicators is not None and pos < len(indicators):
                entry += f" :{indicators[pos]}"
            entries.append(entry)
    return entries if changed else None


def _elementary_items(
    group: str,
    groups: Mapping[str, Sequence[str]],
    varchars: Mapping[str, Any],
    depth: int = 0,
) -> list[tuple[str, str]]:
    """(parent, item) for each elementary item of *group*, subgroups
    written out in order (a VARCHAR stays one item, named bare or as
    ``GROUP.ITEM`` as `data_layout` records a nested one)."""
    leaves: list[tuple[str, str]] = []
    for member in groups.get(group, ()):
        varchar = member in varchars or f"{group}.{member}" in varchars
        if member in groups and not varchar and depth < 16:
            leaves += _elementary_items(member, groups, varchars, depth + 1)
        else:
            leaves.append((group, member))
    return leaves


def _indicator_elements(
    ind: str, groups: Mapping[str, Sequence[str]], occurs: Mapping[str, int], count: int
) -> list[str] | None:
    """The indicator array *ind*'s elements (``IND(1)``...), or ``None``."""
    if not ind:
        return None
    bare = ind.rpartition(".")[2]
    item = bare
    members = groups.get(bare)
    if members and len(members) == 1:
        item = members[0]
    times = occurs.get(item)
    if not times:
        return None
    return [f"{item}({n})" for n in range(1, min(times, count) + 1)]


_DECLARE_CURSOR_RE = re.compile(
    r"^DECLARE\s+(?P<name>[A-Za-z0-9_#$@-]+)\s+CURSOR\s+"
    r"(?:(?P<hold>WITH\s+HOLD)\s+)?FOR\s+(?P<body>.+)$",
    re.IGNORECASE | re.DOTALL,
)
_OPEN_CURSOR_RE = re.compile(r"^OPEN\s+(?P<name>[A-Za-z0-9_#$@-]+)$", re.IGNORECASE)
_CLOSE_CURSOR_RE = re.compile(r"^CLOSE\s+(?P<name>[A-Za-z0-9_#$@-]+)$", re.IGNORECASE)
_FETCH_CURSOR_RE = re.compile(
    r"^FETCH\s+(?:(?:NEXT\s+)?(?:FROM\s+)?)?(?P<name>[A-Za-z0-9_#$@-]+)\s+INTO\s*(?P<into>:.+)$",
    re.IGNORECASE | re.DOTALL,
)
_SELECT_INTO_RE = re.compile(
    r"^SELECT(?:\s+|\s*(?=\())(?P<select>.+?)\s+INTO\s*(?P<into>:.+?)\s+FROM\s+(?P<rest>.+)$",
    re.IGNORECASE | re.DOTALL,
)
_SET_HOST_RE = re.compile(
    r"^SET\s*(?P<into>:[A-Za-z][A-Za-z0-9_.-]*(?:\s*(?:INDICATOR\s*)?:[A-Za-z][A-Za-z0-9_.-]*)?)"
    r"\s*=\s*(?P<expr>.+)$",
    re.IGNORECASE | re.DOTALL,
)
_VALUES_INTO_RE = re.compile(
    r"^VALUES(?:\s+|\s*(?=\())(?P<expr>.+?)\s+INTO\s*(?P<into>:.+)$",
    re.IGNORECASE | re.DOTALL,
)


def _strip_outer_parens(expr: str) -> str:
    """Strip one enclosing `(...)` pair when `expr[0]` matches `expr[-1]`."""
    text = expr.strip()
    if text.startswith("(") and _closing_paren(text, 0) == len(text) - 1:
        return text[1:-1].strip()
    return text


def _unwrap_outer_parens(expr: str) -> str:
    """Repeatedly strip balanced enclosing `(...)` pairs from *expr*."""
    text = expr.strip()
    while (unwrapped := _strip_outer_parens(text)) != text:
        text = unwrapped
    return text


_FETCH_FIRST_RE = re.compile(
    r"\bFETCH\s+FIRST\s+(?:(?P<n>\d+)\s+)?ROWS?\s+ONLY\b", re.IGNORECASE
)
_STRIP_CLAUSES_RE = re.compile(
    r"\b(?:WITH\s+(?:UR|CS|RS|RR)"
    r'(?!\s*(?:\((?:[^)"]|"(?:[^"]|"")*")*\)\s*)?AS\b)'
    r"(?:\s+KEEP\s+(?:UPDATE|SHARE|EXCLUSIVE)\s+LOCKS)?"
    r"|FOR\s+(?:READ|FETCH)\s+ONLY|OPTIMIZE\s+FOR\s+\d+\s+ROWS?"
    r"|QUERYNO\s+\d+|SKIP\s+LOCKED\s+DATA)\b",
    re.IGNORECASE,
)
_CURRENT_DATE_RE = re.compile(r"\bCURRENT[\s_]DATE\b", re.IGNORECASE)
_CURRENT_TIME_RE = re.compile(r"\bCURRENT[\s_]TIME\b", re.IGNORECASE)
_CURRENT_TS_RE = re.compile(r"\bCURRENT[\s_]TIMESTAMP\b", re.IGNORECASE)


@dataclass(frozen=True)
class SqlValidationIssue:
    """One untranslatable DB2 SQL construct detected by :func:`validate_db2_sql`."""

    code: str
    reason: str
    suggestion: str


@dataclass(frozen=True)
class TranslatedSql:
    """Result of translating one DB2 ``EXEC SQL`` statement for SQLite."""

    kind: str
    sql: str
    in_vars: tuple[tuple[str, str | None], ...] = ()
    out_vars: tuple[tuple[str, str | None], ...] = ()
    cursor_name: str | None = None
    with_hold: bool = False


@dataclass(frozen=True)
class SqlExecResult:
    """Execution outcome of one SQL statement against :class:`Db2SqliteEngine`."""

    sqlcode: int
    sqlerrd3: int = 0
    outputs: dict[str, str] = field(default_factory=dict)
    indicators: dict[str, int] = field(default_factory=dict)
    message: str = ""
    #: SQLWARN1: "W" when a string was cut to fit its host variable.
    sqlwarn1: str = ""
    #: The SQLSTATE when the SQLCODE alone does not tell it (-302 is 22001
    #: for a string too long, 22003 for a number too big); "" otherwise.
    sqlstate: str = ""


#: A host variable's room, as the splice sends it: ``("N", whole digits,
#: decimals)`` for a number, ``("X", length)`` for text.
Shape = tuple[Any, ...]


def parse_shapes(text: str) -> dict[str, Shape]:
    """``NAME:N:3:2,NAME2:X:5`` (the splice's ``__SHAPES`` field) as a map."""
    out: dict[str, Shape] = {}
    for part in filter(None, text.split(",")):
        name, *rest = part.split(":")
        try:
            if rest[:1] == ["N"] and len(rest) == 3:
                out[name.upper()] = ("N", int(rest[1]), int(rest[2]))
            elif rest[:1] == ["X"] and len(rest) == 2:
                out[name.upper()] = ("X", int(rest[1]))
        except ValueError:
            continue
    return out


def _host_shape(shapes: Mapping[str, Shape], var: str) -> Shape | None:
    """The room of host variable *var*: a qualified one (``REC.V``) by its
    own shape, else by its last name."""
    name = var.upper().lstrip(":")
    return shapes.get(name) or shapes.get(name.rpartition(".")[2])


def _strip_sql_comments(sql_text: str) -> str:
    """Remove SQL comments and collapse whitespace, both outside string
    literals and double-quoted identifiers only: `'A  B'` keeps its two
    spaces and `"A--B"` its dashes. Comments are found first, so quotes
    inside them cannot pair with a quote in another comment."""
    spans: list[str] = []
    parts: list[str] = []
    text = sql_text
    idx = 0
    while idx < len(text):
        ch = text[idx]
        if text.startswith("--", idx):
            newline = text.find("\n", idx + 2)
            idx = len(text) if newline < 0 else newline + 1
            parts.append(" ")
        elif text.startswith("/*", idx):
            close = text.find("*/", idx + 2)
            if close < 0:
                parts.append(ch)
                idx += 1
            else:
                idx = close + 2
                parts.append(" ")
        elif ch in ("'", '"'):
            quote = ch
            pos = idx + 1
            while pos < len(text):
                if text[pos] == quote:
                    if pos + 1 < len(text) and text[pos + 1] == quote:
                        pos += 2
                        continue
                    pos += 1
                    break
                pos += 1
            else:
                parts.append(ch)
                idx += 1
                continue
            spans.append(text[idx:pos])
            parts.append(f"__LU_STR_{len(spans) - 1}__")
            idx = pos
        else:
            parts.append(ch)
            idx += 1
    cleaned = " ".join("".join(parts).split()).strip().rstrip(";").strip()
    return _unmask_string_literals(cleaned, spans)


def _mask_string_literals(text: str) -> tuple[str, list[str]]:
    literals: list[str] = []

    def _replace(match: re.Match[str]) -> str:
        literals.append(match.group(0))
        return f"__LU_STR_{len(literals) - 1}__"

    return _STRING_LIT_RE.sub(_replace, text), literals


def _unmask_string_literals(text: str, literals: Sequence[str]) -> str:
    # One pass, so a literal whose own text looks like a mask stays as it is.
    return _MASK_RE.sub(lambda m: literals[int(m.group(1))], text)


def _mask_quoted_idents(text: str) -> tuple[str, list[str]]:
    qidents: list[str] = []

    def _replace(match: re.Match[str]) -> str:
        qidents.append(match.group(0))
        return f"__LU_QIDENT_{len(qidents) - 1}__"

    return _QUOTED_IDENT_RE.sub(_replace, text), qidents


def _unmask_quoted_idents(text: str, qidents: Sequence[str]) -> str:
    if not qidents:
        return text
    return _QIDENT_MASK_RE.sub(lambda m: qidents[int(m.group(1))], text)


def _strip_declare_clauses(body: str) -> str:
    """Strip trailing DB2 cursor clauses (``WITH UR``, ``FOR READ ONLY``,
    ``FOR UPDATE [OF ...]``, etc.) outside double-quoted identifiers."""
    masked_q, qidents = _mask_quoted_idents(body)
    stripped = strip_for_update(_STRIP_CLAUSES_RE.sub(" ", masked_q)).strip()
    return _unmask_quoted_idents(stripped, qidents)


def _suggest_mock_sql(cleaned_sql: str) -> str:
    prefix = " ".join(cleaned_sql.split()[:4])
    return (
        f'add a targeted `MOCK SQL "{prefix}"` override for this statement '
        "while keeping the rest of the program on USE REAL SQL"
    )


_WITH_START_RE = re.compile(r"^\s*WITH(?:\s+RECURSIVE)?\b", re.IGNORECASE)
_CTE_NAME_RE = re.compile(r'\s*(?:"(?:[^"]|"")+"|[A-Za-z_#$@][A-Za-z0-9_#$@]*)')
_CTE_AS_RE = re.compile(
    r"\s*\bAS\b(?:\s+(?:NOT\s+)?MATERIALIZED\b)?\s*\(", re.IGNORECASE
)
_CTE_COMMA_RE = re.compile(r"\s*,")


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


def _closing_paren(text: str, open_idx: int) -> int:
    """Index of the ``)`` matching ``text[open_idx] == '('``, skipping quotes,
    or ``-1`` if unmatched."""
    depth = 0
    idx = open_idx
    while idx < len(text):
        ch = text[idx]
        if ch in ("'", '"'):
            idx = _skip_quoted(text, idx)
        elif ch == "(":
            depth += 1
        elif ch == ")":
            depth -= 1
            if depth == 0:
                return idx
        idx += 1
    return -1


def _is_word_char(ch: str) -> bool:
    return ch.isalnum() or ch in "_#$@"


def _keyword_at(text: str, idx: int, target: str) -> bool:
    end = idx + len(target)
    if text[idx:end].upper() != target:
        return False
    before_ok = idx == 0 or not _is_word_char(text[idx - 1])
    after_ok = end >= len(text) or not _is_word_char(text[end])
    return before_ok and after_ok


def _find_depth0_keyword(text: str, keyword: str, start: int = 0) -> int | None:
    """First index >= *start* where *keyword* appears at parenthesis depth 0
    outside quotes with word boundaries, or ``None``."""
    target = keyword.upper()
    depth = 0
    idx = start
    while idx < len(text):
        ch = text[idx]
        if ch in ("'", '"'):
            idx = _skip_quoted(text, idx) + 1
            continue
        if ch == "(":
            depth += 1
        elif ch == ")":
            depth = max(depth - 1, 0)
        elif depth == 0 and _keyword_at(text, idx, target):
            return idx
        idx += 1
    return None


@dataclass(frozen=True)
class _CteDef:
    name: str
    col_names: tuple[str, ...]
    body_start: int
    body_end: int


def _unquote_ident(token: str) -> str:
    if len(token) >= 2 and token[0] == '"' and token[-1] == '"':
        return token[1:-1].replace('""', '"').upper()
    return token.upper()


def _parse_one_cte_def(masked: str, pos: int) -> tuple[_CteDef, int] | None:
    """Parse one ``name [(cols)] AS [[NOT] MATERIALIZED] (...)`` CTE item."""
    name = _CTE_NAME_RE.match(masked, pos)
    if name is None:
        return None
    cte_name = _unquote_ident(name.group(0).strip())
    pos = name.end()
    while pos < len(masked) and masked[pos].isspace():
        pos += 1
    col_names: tuple[str, ...] = ()
    if pos < len(masked) and masked[pos] == "(":
        close_cols = _closing_paren(masked, pos)
        if close_cols < 0:
            return None
        col_names = tuple(
            _unquote_ident(c)
            for c in _split_depth0_commas(masked[pos + 1 : close_cols])
        )
        pos = close_cols + 1
    as_match = _CTE_AS_RE.match(masked, pos)
    if as_match is None:
        return None
    body_start = as_match.end()
    close_body = _closing_paren(masked, body_start - 1)
    if close_body < 0:
        return None
    return _CteDef(cte_name, col_names, body_start, close_body), close_body + 1


def _parse_cte_definitions(masked: str) -> tuple[list[_CteDef], int] | None:
    """Parse ``WITH [RECURSIVE] cte1 AS (...), ... <main>`` into
    ``(cte_defs, main_start)`` or ``None``."""
    start = _WITH_START_RE.match(masked)
    if start is None:
        return None
    pos = start.end()
    defs: list[_CteDef] = []
    while True:
        parsed = _parse_one_cte_def(masked, pos)
        if parsed is None:
            return None
        cte_def, pos = parsed
        defs.append(cte_def)
        comma = _CTE_COMMA_RE.match(masked, pos)
        if comma is None:
            break
        pos = comma.end()
    return (defs, pos) if masked[pos:].strip() else None


def _split_cte_prefix(masked: str) -> tuple[str, str] | None:
    """Split ``WITH [RECURSIVE] cte1 AS (...), cte2 AS (...) <main>`` into
    ``(cte_prefix, main_body)``, or ``None`` if *masked* is not a valid CTE."""
    parsed = _parse_cte_definitions(masked)
    if parsed is None:
        return None
    _, pos = parsed
    return masked[:pos].strip(), masked[pos:].strip()


_CURSOR_BODY_VERBS = frozenset({"SELECT", "VALUES"})
_LEADING_WORD_RE = re.compile(r"^([A-Za-z_]+)(?=\s|\(|$)")


def _leading_verb(text: str) -> str:
    stripped = text.lstrip()
    m = _LEADING_WORD_RE.match(stripped)
    return m.group(1).upper() if m is not None else stripped.split(None, 1)[0].upper()


def _validate_cte(
    masked: str,
    cleaned: str,
    allowed_verbs: frozenset[str] = _CTE_MAIN_VERBS,
) -> SqlValidationIssue | None:
    split = _split_cte_prefix(masked)
    if split is None:
        return SqlValidationIssue(
            code="UNTRANSLATABLE_SQL",
            reason="malformed or incomplete WITH CTE statement",
            suggestion=_suggest_mock_sql(cleaned),
        )
    main_verb = _leading_verb(split[1])
    if main_verb not in allowed_verbs:
        return SqlValidationIssue(
            code="UNTRANSLATABLE_SQL",
            reason=f"WITH CTE main verb {main_verb!r} is outside the supported DB2 core",
            suggestion=_suggest_mock_sql(cleaned),
        )
    return None


def validate_db2_sql(sql_text: str) -> SqlValidationIssue | None:
    """Validate whether *sql_text* sits inside the translatable DB2 core.

    Returns ``None`` when translatable (or declarative), else a
    :class:`SqlValidationIssue` explaining why it is refused and how to
    override just that statement with ``MOCK SQL``.
    """
    cleaned = _strip_sql_comments(sql_text)
    if not cleaned:
        return SqlValidationIssue(
            code="UNTRANSLATABLE_SQL",
            reason="empty EXEC SQL statement",
            suggestion="remove or mock the empty EXEC SQL statement",
        )
    if any(pat.match(cleaned) for pat in _DECLARATIVE_PATTERNS):
        return None
    masked, _ = _mask_string_literals(cleaned)
    for pattern, label in _FORBIDDEN_CONSTRUCTS:
        if pattern.search(masked):
            return SqlValidationIssue(
                code="UNTRANSLATABLE_SQL",
                reason=f"{label} is not supported by SQLite DB2 emulation",
                suggestion=_suggest_mock_sql(cleaned),
            )
    verb = _leading_verb(masked)
    if verb not in _SUPPORTED_VERBS:
        return SqlValidationIssue(
            code="UNTRANSLATABLE_SQL",
            reason=f"SQL verb {verb!r} is outside the supported DB2 core",
            suggestion=_suggest_mock_sql(cleaned),
        )
    return _validate_verb_shape(verb, masked, cleaned)


def _validate_declare_body(body: str, cleaned: str) -> SqlValidationIssue | None:
    unwrapped = _unwrap_outer_parens(_strip_declare_clauses(body))
    if not unwrapped:
        return SqlValidationIssue(
            code="UNTRANSLATABLE_SQL",
            reason="empty DECLARE CURSOR query body",
            suggestion=_suggest_mock_sql(cleaned),
        )
    if _WITH_START_RE.match(unwrapped) is not None:
        return _validate_cte(unwrapped, cleaned, allowed_verbs=_CURSOR_BODY_VERBS)
    lead = _leading_verb(unwrapped)
    if lead in _CURSOR_BODY_VERBS:
        return None
    return SqlValidationIssue(
        code="UNTRANSLATABLE_SQL",
        reason=f"DECLARE CURSOR body verb {lead!r} is outside the supported DB2 core",
        suggestion=_suggest_mock_sql(cleaned),
    )


def _validate_verb_shape(
    verb: str, masked: str, cleaned: str
) -> SqlValidationIssue | None:
    if verb == "SET" and not _SET_HOST_RE.match(masked):
        return SqlValidationIssue(
            code="UNTRANSLATABLE_SQL",
            reason="only SET :host-variable = expression is supported",
            suggestion=_suggest_mock_sql(cleaned),
        )
    if verb == "DECLARE":
        decl = _DECLARE_CURSOR_RE.match(masked)
        if decl is None:
            return SqlValidationIssue(
                code="UNTRANSLATABLE_SQL",
                reason="unsupported DECLARE form (only CURSOR and TABLE are supported)",
                suggestion=_suggest_mock_sql(cleaned),
            )
        return _validate_declare_body(decl.group("body"), cleaned)
    if verb == "WITH":
        return _validate_cte(masked, cleaned)
    return None


def _normalize_var_name(name: str) -> str:
    return name.strip().lstrip(":").upper()


_LIKE_HOST_RE = re.compile(r"\bLIKE\s+(?=:)", re.IGNORECASE)


def like_pattern_vars(sql_text: str) -> frozenset[str]:
    """The host variables *sql_text* uses as a LIKE pattern. Db2 keeps a
    fixed-length pattern variable's trailing blanks (``LIKE :WS-NAME``
    with ``PIC X(10)`` holding ``a%`` wants a value ending in eight
    blanks), so the splice sends these untrimmed."""
    masked = _STRING_LIT_RE.sub("''", sql_text)
    names: set[str] = set()
    for like in _LIKE_HOST_RE.finditer(masked):
        host = _HOST_VAR_RE.match(masked, like.end())
        if host is not None:
            names.add(_normalize_var_name(host.group("var")))
    return frozenset(names)


def _parse_into_targets(into_clause: str) -> tuple[tuple[str, str | None], ...]:
    targets: list[tuple[str, str | None]] = []
    for match in _HOST_VAR_RE.finditer(into_clause):
        var = _normalize_var_name(match.group("var"))
        ind = _normalize_var_name(match.group("ind")) if match.group("ind") else None
        targets.append((var, ind))
    return tuple(targets)


def _apply_schema_map(masked: str, schema_map: Mapping[str, str] | None) -> str:
    if not schema_map:
        return masked
    for qual in sorted(schema_map, key=len, reverse=True):
        target = schema_map[qual]
        if target == qual:
            continue  # an unqualified name SQLite knows as written
        pat = re.compile(
            rf'(?<![A-Za-z0-9_."]){re.escape(qual)}(?![A-Za-z0-9_."])', re.I
        )
        masked = pat.sub(f'"{target}"', masked)
    return masked


def _make_datetime_param_checker(
    in_vars: Sequence[tuple[str, str | None]],
    host_vars: Mapping[str, Any] | None,
) -> Callable[[int], bool] | None:
    if not host_vars:
        return None
    upper_vars = {k.upper(): v for k, v in host_vars.items()}

    def _check(idx: int) -> bool:
        if idx < 0 or idx >= len(in_vars):
            return False
        var, ind = in_vars[idx]
        if ind is not None:
            ind_val = upper_vars.get(ind)
            if ind_val is not None and _is_negative_indicator(ind_val):
                return False
        return is_datetime_text(upper_vars.get(var))

    return _check


def _rewrite_db2_idioms(
    sql_body: str,
    schema_map: Mapping[str, str] | None = None,
    *,
    decimal_columns: Mapping[str, Mapping[str, bool]] | None = None,
    datetime_columns: Mapping[str, Mapping[str, bool]] | None = None,
    host_vars: Mapping[str, Any] | None = None,
    allow_bare_alias: bool = True,
) -> tuple[str, tuple[tuple[str, str | None], ...]]:
    """Rewrite DB2 clauses, special registers, schema qualifiers, and host
    variables into SQLite ``?`` placeholders, and arithmetic into the exact
    functions of :mod:`lucille.mock.runtime.db2_exact`."""
    masked, literals = _mask_string_literals(sql_body)
    masked, qidents = _mask_quoted_idents(masked)
    masked = _STRIP_CLAUSES_RE.sub(" ", masked)
    masked = _CURRENT_TS_RE.sub("__LU_CURRENT_TIMESTAMP()", masked)
    masked = _CURRENT_DATE_RE.sub("__LU_CURRENT_DATE()", masked)
    masked = _CURRENT_TIME_RE.sub("__LU_CURRENT_TIME()", masked)
    masked = rewrite_syntax(masked, literals)
    masked = _FETCH_FIRST_RE.sub(
        lambda m: f"LIMIT {m.group('n') or '1'}",
        masked,
    )
    masked = _apply_schema_map(masked, schema_map)
    in_vars: list[tuple[str, str | None]] = []

    def _replace_host(match: re.Match[str]) -> str:
        var = _normalize_var_name(match.group("var"))
        ind = _normalize_var_name(match.group("ind")) if match.group("ind") else None
        in_vars.append((var, ind))
        return "?"

    masked = _HOST_VAR_RE.sub(_replace_host, masked)
    masked = _unmask_quoted_idents(masked, qidents)
    masked = _rewrite_durations_and_arithmetic(
        masked,
        literals,
        decimal_columns=decimal_columns,
        datetime_columns=datetime_columns,
        is_datetime_param=_make_datetime_param_checker(in_vars, host_vars),
        allow_bare_alias=allow_bare_alias,
    )
    masked, ebcdic_qidents = _mask_quoted_idents(masked)
    masked = _ebcdic_order_by(_ebcdic_compares(masked))
    masked = _unmask_quoted_idents(masked, ebcdic_qidents)
    return _unmask_string_literals(" ".join(masked.split()), literals), tuple(in_vars)


#: A comparison whose right operand is a string literal (masked) or a host
#: variable: ``SUBSTR(ID, 1, 1) > '9'``.
_COMPARE_OPERAND_RE = re.compile(
    r"(?P<op><>|!=|<=|>=|=|<|>)"
    r"(?P<sp>\s*)(?P<operand>__LU_STR_\d+__|\?)(?!\s*COLLATE\b)",
    re.IGNORECASE,
)
#: A comparison whose left operand is a string literal (masked) or host variable:
#: ``'9' > SUBSTR(ID, 1, 1)``, ``? <= TRIM(Y)``.
_LHS_COMPARE_RE = re.compile(
    r"(?<![A-Za-z0-9_])(?P<operand>__LU_STR_\d+__|\?)"
    r"(?!\s*COLLATE\b)"
    r"(?P<sp>\s*)(?P<op><>|!=|<=|>=|=|<|>)",
    re.IGNORECASE,
)
_IN_LIST_RE = re.compile(r"\b(?:NOT\s+)?IN\s*\(", re.IGNORECASE)
_IN_SUBQUERY_RE = re.compile(r"^\s*(?:SELECT|WITH)\b", re.IGNORECASE)
_IN_TEXT_ITEM_RE = re.compile(r"__LU_STR_\d+__|\?")
_IN_TEXT_PREFIX_RE = re.compile(r"(?:__LU_STR_\d+__|\?)\s*$")
_TRAILING_COLLATE_RE = re.compile(r"\bCOLLATE\s+[A-Za-z0-9_]+\s*$", re.IGNORECASE)
_NON_FUNC_BEFORE_PAREN = frozenset(
    {
        "WHERE",
        "AND",
        "OR",
        "NOT",
        "ON",
        "HAVING",
        "WHEN",
        "THEN",
        "ELSE",
        "CASE",
        "SELECT",
        "SET",
        "VALUES",
    }
)


def _is_row_value_prefix(prefix: str) -> bool:
    """Whether *prefix* ends with a parenthesized row-value tuple ``(a, b)``."""
    trimmed = prefix.rstrip()
    if not trimmed.endswith(")"):
        return False
    depth = 0
    open_idx = -1
    has_comma = False
    idx = len(trimmed) - 1
    while idx >= 0:
        ch = trimmed[idx]
        if ch in ('"', "'"):
            idx = _skip_quoted_back(trimmed, idx) - 1
            continue
        if ch == ")":
            depth += 1
        elif ch == "(":
            depth -= 1
            if depth == 0:
                open_idx = idx
                break
        elif ch == "," and depth == 1:
            has_comma = True
        idx -= 1
    if open_idx < 0 or not has_comma:
        return False
    before = trimmed[:open_idx].rstrip()
    if before and (_is_word_char(before[-1]) or before[-1] == '"'):
        word_start = len(before)
        while word_start > 0 and _is_word_char(before[word_start - 1]):
            word_start -= 1
        return before[word_start:].upper() in _NON_FUNC_BEFORE_PAREN
    return True


def _ebcdic_in_lists(masked: str) -> str:
    """Attach ``COLLATE EBCDIC`` to the LHS of ``[NOT] IN (...)`` value lists."""
    pos = 0
    while (m := _IN_LIST_RE.search(masked, pos)) is not None:
        open_paren = m.end() - 1
        close = _closing_paren(masked, open_paren)
        if close < 0:
            break
        inner = masked[open_paren + 1 : close]
        prefix = masked[: m.start()]
        has_text = bool(
            _IN_TEXT_ITEM_RE.search(inner) or _IN_TEXT_PREFIX_RE.search(prefix)
        )
        if (
            _IN_SUBQUERY_RE.match(inner)
            or not has_text
            or _TRAILING_COLLATE_RE.search(prefix)
            or _is_row_value_prefix(prefix)
        ):
            pos = m.end()
            continue
        insert = "COLLATE EBCDIC "
        masked = masked[: m.start()] + insert + masked[m.start() :]
        pos = m.end() + len(insert)
    return masked


def _find_matching_end(text: str, case_pos: int) -> int | None:
    """Index immediately after the ``END`` matching ``CASE`` at *case_pos*."""
    depth = 0
    idx = case_pos + 4
    while idx < len(text):
        ch = text[idx]
        if ch in ("'", '"'):
            idx = _skip_quoted(text, idx) + 1
            continue
        if ch == "(":
            close = _closing_paren(text, idx)
            idx = (close + 1) if close >= 0 else len(text)
            continue
        if _keyword_at(text, idx, "CASE"):
            depth += 1
            idx += 4
            continue
        if _keyword_at(text, idx, "END"):
            if depth == 0:
                return idx + 3
            depth -= 1
            idx += 3
            continue
        idx += 1
    return None


def _ebcdic_compares_in_update_head(head: str) -> str:
    """Apply EBCDIC compares only inside parenthesized subqueries and
    ``CASE ... END`` expressions within an ``UPDATE ... SET`` clause,
    leaving top-level ``SET col = value`` assignments untouched."""
    set_pos = _find_depth0_keyword(head, "SET")
    if set_pos is None:
        return head
    out: list[str] = []
    last = 0
    idx = set_pos + 3
    while idx < len(head):
        ch = head[idx]
        if ch in ("'", '"'):
            idx = _skip_quoted(head, idx) + 1
            continue
        if ch == "(":
            close = _closing_paren(head, idx)
            if close >= 0:
                out.append(head[last : idx + 1])
                out.append(_ebcdic_compares(head[idx + 1 : close]))
                out.append(")")
                idx = last = close + 1
                continue
        elif _keyword_at(head, idx, "CASE"):
            end_pos = _find_matching_end(head, idx)
            if end_pos is not None:
                out.append(head[last:idx])
                out.append(_ebcdic_compares_expr(head[idx:end_pos]))
                idx = last = end_pos
                continue
        idx += 1
    out.append(head[last:])
    return "".join(out)


def _find_between_and(text: str, start: int) -> int | None:
    """Index of the ``AND`` pairing with ``BETWEEN`` whose lower bound starts at
    *start*, skipping quotes, balanced parentheses, and ``CASE ... END`` blocks."""
    idx = start
    while idx < len(text):
        ch = text[idx]
        if ch in ("'", '"'):
            idx = _skip_quoted(text, idx) + 1
        elif ch == "(":
            close = _closing_paren(text, idx)
            if close < 0:
                return None
            idx = close + 1
        elif ch == ")":
            return None
        elif _keyword_at(text, idx, "CASE"):
            end_pos = _find_matching_end(text, idx)
            if end_pos is None:
                return None
            idx = end_pos
        elif _keyword_at(text, idx, "AND"):
            return idx
        else:
            idx += 1
    return None


def _between_span_at(text: str, idx: int) -> tuple[int, int] | None:
    """If ``[NOT] BETWEEN`` starts at *idx*, return ``(insert_pos, after_between)``."""
    if _keyword_at(text, idx, "NOT"):
        pos = idx + 3
        while pos < len(text) and text[pos].isspace():
            pos += 1
        if pos > idx + 3 and _keyword_at(text, pos, "BETWEEN"):
            return idx, pos + 7
        return None
    if _keyword_at(text, idx, "BETWEEN"):
        return idx, idx + 7
    return None


def _ebcdic_between_bounds(masked: str) -> str:
    """Attach ``COLLATE EBCDIC`` to the LHS of every ``[NOT] BETWEEN <lo> AND
    <hi>`` predicate so both bounds (literals, host variables, ``CASE ... END``,
    parenthesized expressions, subqueries) evaluate in EBCDIC order for text
    while numeric comparisons remain unaffected."""
    inserts: list[int] = []
    idx = 0
    while idx < len(masked):
        ch = masked[idx]
        if ch in ("'", '"'):
            idx = _skip_quoted(masked, idx) + 1
            continue
        span = _between_span_at(masked, idx)
        if span is not None:
            insert_pos, after_between = span
            prefix = masked[:insert_pos]
            if (
                prefix.strip()
                and _find_between_and(masked, after_between) is not None
                and not _TRAILING_COLLATE_RE.search(prefix)
                and not _is_row_value_prefix(prefix)
            ):
                inserts.append(insert_pos)
            idx = after_between
            continue
        idx += 1
    if not inserts:
        return masked
    out = masked
    for pos in sorted(set(inserts), reverse=True):
        pad = " " if pos > 0 and not out[pos - 1].isspace() else ""
        out = f"{out[:pos]}{pad}COLLATE EBCDIC {out[pos:]}"
    return out


def _ebcdic_compares_expr(masked: str) -> str:
    text = _ebcdic_in_lists(masked)
    text = _LHS_COMPARE_RE.sub(
        lambda m: f"{m.group('operand')} COLLATE EBCDIC{m.group('sp')}{m.group('op')}",
        text,
    )
    text = _ebcdic_between_bounds(text)
    return _COMPARE_OPERAND_RE.sub(
        lambda m: f"{m.group('op')}{m.group('sp')}{m.group('operand')} COLLATE EBCDIC",
        text,
    )


def _ebcdic_compares(masked: str) -> str:
    """Compare text in Db2's EBCDIC order wherever a literal or host
    variable is an operand (right-hand, left-hand, or ``IN (...)`` list): a
    character column carries ``COLLATE EBCDIC`` itself, but an expression
    (``SUBSTR``, ``UPPER``) has none, and SQLite then compares in ASCII.
    An UPDATE's top-level SET assignments are no comparisons; only its
    depth-0 WHERE and nested SET subqueries / CASE expressions are."""
    if (cte := _split_cte_prefix(masked)) is not None:
        return f"{_ebcdic_compares(cte[0])} {_ebcdic_compares(cte[1])}"
    if re.match(r"\s*UPDATE\b", masked, re.IGNORECASE):
        where_pos = _find_depth0_keyword(masked, "WHERE")
        if where_pos is None:
            return _ebcdic_compares_in_update_head(masked)
        return _ebcdic_compares_in_update_head(
            masked[:where_pos]
        ) + _ebcdic_compares_expr(masked[where_pos:])
    return _ebcdic_compares_expr(masked)


_ORDER_BY_RE = re.compile(r"\bORDER\s+BY\b", re.IGNORECASE)
_ORDER_END_RE = re.compile(
    r"\b(?:LIMIT|OFFSET|FOR|OPTIMIZE|WITH|UNION|EXCEPT|INTERSECT)(?![A-Za-z0-9_#$@])",
    re.IGNORECASE,
)


def _find_order_by(text: str) -> re.Match[str] | None:
    """Find the first ``ORDER BY`` clause in *text* outside quotes."""
    idx = 0
    while idx < len(text):
        ch = text[idx]
        if ch in ("'", '"'):
            idx = _skip_quoted(text, idx) + 1
            continue
        if ch in ("O", "o") and (idx == 0 or not _is_word_char(text[idx - 1])):
            m = _ORDER_BY_RE.match(text, idx)
            if m is not None:
                return m
        idx += 1
    return None


def _is_order_clause_end(rest: str, idx: int) -> bool:
    return bool(
        _ORDER_END_RE.match(rest, idx)
        and (idx == 0 or not _is_word_char(rest[idx - 1]))
    )


def _split_order_terms(rest: str) -> tuple[list[str], int]:
    """Split an ``ORDER BY`` tail into terms and end offset, skipping quotes."""
    depth, terms, start, idx = 0, [], 0, 0
    while idx < len(rest):
        char = rest[idx]
        if char in ("'", '"'):
            idx = _skip_quoted(rest, idx) + 1
            continue
        if char == "(":
            depth += 1
        elif char == ")":
            if depth == 0:
                break
            depth -= 1
        elif char == "," and depth == 0:
            terms.append(rest[start:idx])
            start = idx + 1
        elif depth == 0 and _is_order_clause_end(rest, idx):
            break
        idx += 1
    terms.append(rest[start:idx])
    return terms, idx


def _ebcdic_order_by(masked: str) -> str:
    """Each top-level ``ORDER BY`` term sorted in EBCDIC order, an
    expression too (``ORDER BY UPPER(ID)``): a collation orders text only,
    so a numeric term sorts as before."""
    out: list[str] = []
    rest = masked
    while (m := _find_order_by(rest)) is not None:
        out.append(rest[: m.end()])
        rest = rest[m.end() :]
        terms, end = _split_order_terms(rest)
        out.append(",".join(_collated_term(t) for t in terms))
        rest = rest[end:]
    out.append(rest)
    return "".join(out)


_DIRECTION_RE = re.compile(
    r"(?:\s+(?:ASC|DESC)(?:\s+NULLS\s+(?:FIRST|LAST))?|\s+NULLS\s+(?:FIRST|LAST))\s*$",
    re.I,
)
_POSITION_ORDER_RE = re.compile(
    r"^(?P<num>\s*\d+)(?P<dir>(?:\s+(?:ASC|DESC))?(?:\s+NULLS\s+(?:FIRST|LAST))?)$",
    re.I,
)


def _collated_term(term: str) -> str:
    stripped = term.rstrip()
    if not stripped.strip():
        return term
    trailing = term[len(stripped) :]
    position = _POSITION_ORDER_RE.fullmatch(stripped)
    if position:  # a column position
        number = position.group("num")
        direction = position.group("dir")
        return f"{number}{_db2_nulls(direction)}{trailing}"
    m = _DIRECTION_RE.search(stripped)
    body, direction = (stripped[: m.start()], m.group(0)) if m else (stripped, "")
    if "(" in body and _find_order_by(body) is not None:
        body = _ebcdic_order_by(body)
    if _TRAILING_COLLATE_RE.search(body):
        return f"{body}{_db2_nulls(direction)}{trailing}"
    return f"{body} COLLATE EBCDIC{_db2_nulls(direction)}{trailing}"


def _db2_nulls(direction: str) -> str:
    """*direction* with Db2's place for nulls: a null is higher than any
    value, so last in ascending order and first in descending order (SQLite
    puts them first in ascending order). One coded stays."""
    if re.search(r"\bNULLS\b", direction, re.I):
        return direction
    if re.search(r"\bDESC\b", direction, re.I):
        return f"{direction} NULLS FIRST"
    return f"{direction or ' ASC'} NULLS LAST"


def _translate_cursor_or_txn(
    shape: str,
    literals: Sequence[str],
    schema_map: Mapping[str, str] | None,
    decimal_columns: Mapping[str, Mapping[str, bool]] | None,
    datetime_columns: Mapping[str, Mapping[str, bool]] | None,
    host_vars: Mapping[str, Any] | None,
) -> TranslatedSql | None:
    upper = shape.upper()
    if upper == "COMMIT" or upper.startswith("COMMIT "):
        return TranslatedSql(kind="COMMIT", sql="COMMIT")
    if upper == "ROLLBACK" or upper.startswith("ROLLBACK "):
        return TranslatedSql(kind="ROLLBACK", sql="ROLLBACK")
    if (m := _DECLARE_CURSOR_RE.match(shape)) is not None:
        body = _unwrap_outer_parens(_strip_declare_clauses(m.group("body")))
        sql, in_vars = _rewrite_db2_idioms(
            _unmask_string_literals(body, literals),
            schema_map,
            decimal_columns=decimal_columns,
            datetime_columns=datetime_columns,
            host_vars=host_vars,
        )
        return TranslatedSql(
            kind="DECLARE",
            sql=sql,
            in_vars=in_vars,
            cursor_name=m.group("name").upper(),
            with_hold=bool(m.group("hold")),
        )
    if (m := _OPEN_CURSOR_RE.match(shape)) is not None:
        return TranslatedSql(kind="OPEN", sql="", cursor_name=m.group("name").upper())
    if (m := _CLOSE_CURSOR_RE.match(shape)) is not None:
        return TranslatedSql(kind="CLOSE", sql="", cursor_name=m.group("name").upper())
    if (m := _FETCH_CURSOR_RE.match(shape)) is not None:
        return TranslatedSql(
            kind="FETCH",
            sql="",
            out_vars=_parse_into_targets(m.group("into")),
            cursor_name=m.group("name").upper(),
        )
    return None


def _translate_cte(
    shape: str,
    cleaned: str,
    literals: Sequence[str],
    schema_map: Mapping[str, str] | None,
    decimal_columns: Mapping[str, Mapping[str, bool]] | None,
    datetime_columns: Mapping[str, Mapping[str, bool]] | None,
    host_vars: Mapping[str, Any] | None,
) -> TranslatedSql:
    split = _split_cte_prefix(shape)
    assert split is not None
    cte_prefix, main_body = split
    if (m := _SELECT_INTO_RE.match(main_body)) is not None:
        select_sql = (
            f"{_unmask_string_literals(cte_prefix, literals)} "
            f"SELECT {_unmask_string_literals(m.group('select'), literals)} "
            f"FROM {_unmask_string_literals(m.group('rest'), literals)}"
        )
        sql, in_vars = _rewrite_db2_idioms(
            select_sql,
            schema_map,
            decimal_columns=decimal_columns,
            datetime_columns=datetime_columns,
            host_vars=host_vars,
        )
        return TranslatedSql(
            kind="SELECT_INTO",
            sql=sql,
            in_vars=in_vars,
            out_vars=_parse_into_targets(m.group("into")),
        )
    main_verb = _leading_verb(main_body)
    sql, in_vars = _rewrite_db2_idioms(
        cleaned,
        schema_map,
        decimal_columns=decimal_columns,
        datetime_columns=datetime_columns,
        host_vars=host_vars,
    )
    return TranslatedSql(kind=main_verb, sql=sql, in_vars=in_vars)


def translate_db2_sql(
    sql_text: str,
    schema_map: Mapping[str, str] | None = None,
    *,
    decimal_columns: Mapping[str, Mapping[str, bool]] | None = None,
    datetime_columns: Mapping[str, Mapping[str, bool]] | None = None,
    host_vars: Mapping[str, Any] | None = None,
) -> TranslatedSql:
    """Translate a validated DB2 SQL statement into a :class:`TranslatedSql`."""
    issue = validate_db2_sql(sql_text)
    if issue is not None:
        raise ValueError(f"{issue.code}: {issue.reason} ({issue.suggestion})")
    cleaned = _strip_sql_comments(sql_text)
    # Clause keywords are looked for with the literals masked, so the INTO
    # of `SELECT 'A INTO B' INTO :X` is the second one; the text handed on
    # carries the literals again.
    shape, literals = _mask_string_literals(cleaned)

    def text(part: str) -> str:
        return _unmask_string_literals(part, literals)

    ctrl = _translate_cursor_or_txn(
        shape, literals, schema_map, decimal_columns, datetime_columns, host_vars
    )
    if ctrl is not None:
        return ctrl
    verb = _leading_verb(shape)
    if verb == "WITH":
        return _translate_cte(
            shape,
            cleaned,
            literals,
            schema_map,
            decimal_columns,
            datetime_columns,
            host_vars,
        )
    if (m := _SELECT_INTO_RE.match(shape)) is not None:
        select_sql = f"SELECT {text(m.group('select'))} FROM {text(m.group('rest'))}"
        sql, in_vars = _rewrite_db2_idioms(
            select_sql,
            schema_map,
            decimal_columns=decimal_columns,
            datetime_columns=datetime_columns,
            host_vars=host_vars,
        )
        return TranslatedSql(
            kind="SELECT_INTO",
            sql=sql,
            in_vars=in_vars,
            out_vars=_parse_into_targets(m.group("into")),
        )
    if (m := _SET_HOST_RE.match(shape)) is not None:  # SET :HV = expression
        sql, in_vars = _rewrite_db2_idioms(
            f"SELECT {text(m.group('expr'))}",
            schema_map,
            decimal_columns=decimal_columns,
            datetime_columns=datetime_columns,
            host_vars=host_vars,
            allow_bare_alias=False,
        )
        return TranslatedSql(
            kind="SELECT_INTO",
            sql=sql,
            in_vars=in_vars,
            out_vars=_parse_into_targets(m.group("into")),
        )
    if (m := _VALUES_INTO_RE.match(shape)) is not None:
        expr = _strip_outer_parens(m.group("expr"))
        sql, in_vars = _rewrite_db2_idioms(
            f"SELECT {text(expr)}",
            schema_map,
            decimal_columns=decimal_columns,
            datetime_columns=datetime_columns,
            host_vars=host_vars,
            allow_bare_alias=False,
        )
        return TranslatedSql(
            kind="SELECT_INTO",
            sql=sql,
            in_vars=in_vars,
            out_vars=_parse_into_targets(m.group("into")),
        )
    sql, in_vars = _rewrite_db2_idioms(
        cleaned,
        schema_map,
        decimal_columns=decimal_columns,
        datetime_columns=datetime_columns,
        host_vars=host_vars,
    )
    return TranslatedSql(kind=verb, sql=sql, in_vars=in_vars)


def real_sql_text(site: Any) -> str:
    """The SQL of a boundary site as the program wrote it, comments out and
    whitespace collapsed outside its literals. The site's match text will
    not do: it is upper-cased, literals included."""
    written = getattr(getattr(site, "statement", None), "sql_text", "") or ""
    return _strip_sql_comments(written or getattr(site, "match_text", "") or "")


_EXEC_DECLARE_CURSOR_RE = re.compile(
    r"\bEXEC\s+SQL\s+(DECLARE\s+[A-Za-z0-9_#$@-]+\s+CURSOR\b.*?)\s*END-EXEC",
    re.IGNORECASE | re.DOTALL,
)


def declared_cursors(source_lines: Sequence[str]) -> dict[str, str]:
    """The text of every `EXEC SQL DECLARE c CURSOR FOR ...` of a program
    (normalized lines), by cursor name. A DECLARE is not a statement the
    program runs, so the engine is handed these once its schema is loaded
    and the splice sends each one's host variables with its OPEN."""
    text = "\n".join(
        line.split("*>", 1)[0] for line in source_lines if line[:1] not in ("*", "/")
    )
    out: dict[str, str] = {}
    for match in _EXEC_DECLARE_CURSOR_RE.finditer(text):
        declaration = _strip_sql_comments(match.group(1))
        try:
            translated = translate_db2_sql(declaration)
        except ValueError:
            continue  # an untranslatable cursor: its OPEN answers -504
        if translated.kind == "DECLARE" and translated.cursor_name:
            out[translated.cursor_name] = declaration
    return out


# ---------------------------------------------------------------------------
# DDL -> SQLite schema conversion
# ---------------------------------------------------------------------------


#: Digits SQLite keeps exactly: a 64-bit integer holds any 18-digit value,
#: and a binary64 REAL gives back any decimal of 15 significant digits.
_EXACT_INTEGER_DIGITS = 18
_EXACT_REAL_DIGITS = 15
_DECIMAL_TYPES = ("DECIMAL", "DEC", "NUMERIC", "NUM")
_DECIMAL_SHAPE_RE = re.compile(r"\(\s*(\d+)\s*(?:,\s*(\d+)\s*)?\)")


class UnsupportedDdl(ValueError):
    """The DDL holds something the SQLite emulation cannot keep exactly."""


class SeedError(ValueError):
    """A seed row the table refuses (a duplicate key, a null in a NOT NULL
    column, a value beyond its column's limits)."""


def _decimal_type(db2_type: str) -> str:
    """The SQLite type that holds a fixed-point column exactly, or
    `UnsupportedDdl`: a value rounded on the way in would read back wrong
    with SQLCODE 0."""
    shape = _DECIMAL_SHAPE_RE.search(db2_type)
    precision = int(shape.group(1)) if shape else 5
    scale = int(shape.group(2) or 0) if shape else 0
    if scale == 0:
        if precision <= _EXACT_INTEGER_DIGITS:
            return "INTEGER"
    elif precision <= _EXACT_REAL_DIGITS:
        return "REAL"
    raise UnsupportedDdl(
        f"{db2_type.strip()} cannot be kept exactly by the SQLite emulation "
        f"(up to {_EXACT_INTEGER_DIGITS} digits without a scale, "
        f"{_EXACT_REAL_DIGITS} with one)"
    )


def _sqlite_type(db2_type: str) -> str:
    base = db2_type.upper().split("(", 1)[0].strip()
    if base in ("SMALLINT", "INTEGER", "INT", "BIGINT"):
        return "INTEGER"
    if base in _DECIMAL_TYPES:
        return _decimal_type(db2_type)
    if base in ("FLOAT", "DOUBLE", "REAL"):
        return "REAL"
    if base in ("BLOB", "BINARY", "VARBINARY"):
        return "BLOB"
    return "TEXT"


#: Character column types: Db2 for z/OS compares and sorts them in EBCDIC.
_CHARACTER_TYPES = frozenset(
    {"CHAR", "CHARACTER", "VARCHAR", "LONG", "CLOB", "GRAPHIC", "VARGRAPHIC"}
)


def _is_character(db2_type: str) -> bool:
    words = db2_type.upper().split("(", 1)[0].split()
    return bool(words) and words[0] in _CHARACTER_TYPES


def _ebcdic_collation(left: str, right: str) -> int:
    """Db2 for z/OS's order of character data: by EBCDIC (code page 037)
    bytes, so lower case sorts before upper case and letters before
    digits (``a001 < A001 < 1001``). Db2 compares two strings padded with
    blanks to one length, so trailing blanks never make them differ
    (``'0001  ' = '0001'``)."""
    a = left.rstrip(" ").encode("latin-1", errors="replace").translate(EBCDIC_TABLE)
    b = right.rstrip(" ").encode("latin-1", errors="replace").translate(EBCDIC_TABLE)
    return (a > b) - (a < b)


def _db2_like(pattern: Any, value: Any, escape: Any = None) -> int | None:
    """``value LIKE pattern [ESCAPE escape]`` as Db2 matches it: ``%`` any
    run, ``_`` one character, case as written (SQLite's own ``like``
    ignores ASCII case). Null in, null out."""
    if pattern is None or value is None:
        return None
    esc = str(escape) if escape is not None else None
    if esc is not None and len(esc) != 1:
        raise sqlite3.OperationalError("ESCAPE expression must be a single character")
    return 1 if _like_match(_like_tokens(str(pattern), esc), str(value)) else 0


_ANY_ONE = object()
_ANY_RUN = object()


def _like_tokens(pattern: str, esc: str | None) -> list[object]:
    """*pattern* as tokens: a character to match, ``_ANY_ONE`` or
    ``_ANY_RUN``; the escape character makes the next one literal."""
    tokens: list[object] = []
    chars = iter(pattern)
    for char in chars:
        if esc is not None and char == esc:
            tokens.append(next(chars, ""))
        elif char == "%":
            if not tokens or tokens[-1] is not _ANY_RUN:
                tokens.append(_ANY_RUN)
        elif char == "_":
            tokens.append(_ANY_ONE)
        else:
            tokens.append(char)
    return tokens


def _like_match(tokens: list[object], value: str) -> bool:
    """Wildcard match in O(len(tokens) * len(value)) at worst: on a mismatch
    only the last ``%`` is retried, one character further (no regex
    backtracking, which is exponential in the number of ``%``)."""
    t = v = 0
    star_t = star_v = -1
    while v < len(value):
        token = tokens[t] if t < len(tokens) else None
        if token is _ANY_RUN:
            star_t, star_v = t, v
            t += 1
        elif token is not None and (token is _ANY_ONE or token == value[v]):
            t += 1
            v += 1
        elif star_t >= 0:
            star_v += 1
            t, v = star_t + 1, star_v
        else:
            return False
    while t < len(tokens) and tokens[t] is _ANY_RUN:
        t += 1
    return t == len(tokens)


def _sqlite_default(col: DdlColumn, col_type: str) -> str:
    if col.default is None:
        return ""
    if col.default_is_string:
        # A quoted constant stays one: '007' is not 7, 'NULL' is not null,
        # and '(type default)' is that text, not the sentinel.
        return " DEFAULT '" + col.default.replace("'", "''") + "'"
    if col.default == SYSTEM_DEFAULT:
        # Db2's WITH DEFAULT: a date, time or timestamp column gets the
        # current one (the emulator's clock), a number 0, text blanks.
        kind = col.data_type.upper().split("(", 1)[0].strip()
        if kind in ("DATE", "TIME", "TIMESTAMP"):
            return f" DEFAULT (__LU_CURRENT_{kind}())"
        return " DEFAULT 0" if col_type in ("INTEGER", "REAL") else " DEFAULT ''"
    raw = col.default.strip()
    upper = raw.upper()
    # The emulator's clock, as a statement naming the register reads it.
    if upper in ("CURRENT DATE", "CURRENT_DATE"):
        return " DEFAULT (__LU_CURRENT_DATE())"
    if upper in ("CURRENT TIME", "CURRENT_TIME"):
        return " DEFAULT (__LU_CURRENT_TIME())"
    if upper in ("CURRENT TIMESTAMP", "CURRENT_TIMESTAMP"):
        return " DEFAULT (__LU_CURRENT_TIMESTAMP())"
    if upper == "NULL":
        return " DEFAULT NULL"
    return f" DEFAULT {raw}"


#: The name of the CHECK that holds a fixed-point column to its precision;
#: SQLite names it in the error, which is how the engine answers -406.
_DECIMAL_CHECK_PREFIX = "__LU_DEC_"


def _decimal_shape(db2_type: str) -> tuple[int, int] | None:
    """(precision, scale) of a fixed-point column type, else None."""
    if db2_type.upper().split("(", 1)[0].strip() not in _DECIMAL_TYPES:
        return None
    shape = _DECIMAL_SHAPE_RE.search(db2_type)
    if shape is None:
        return 5, 0
    return int(shape.group(1)), int(shape.group(2) or 0)


_INTEGER_DIGITS = {"SMALLINT": 5, "INTEGER": 10, "INT": 10, "BIGINT": 19}


def _column_shape(db2_type: str) -> tuple[int, int] | None:
    """(whole digits, decimals) of a numeric column, for DIGITS."""
    shape = _decimal_shape(db2_type)
    if shape is not None:
        return shape[0] - shape[1], shape[1]
    base = db2_type.upper().split("(", 1)[0].strip()
    return (_INTEGER_DIGITS[base], 0) if base in _INTEGER_DIGITS else None


def _decimal_check(col: DdlColumn) -> str:
    """The CHECK refusing a value with more whole digits than the column
    has (Db2's SQLCODE -406); extra decimals are cut, not refused."""
    shape = _decimal_shape(col.data_type)
    if shape is None:
        return ""
    name = col.name.upper()
    limit = 10 ** (shape[0] - shape[1])
    return (
        f' CONSTRAINT "{_DECIMAL_CHECK_PREFIX}{name}"'
        f" CHECK (TYPEOF(\"{name}\") NOT IN ('integer', 'real')"
        f' OR ("{name}" > -{limit} AND "{name}" < {limit}))'
    )


#: The CHECKs that hold a column to its Db2 type's limits (`_limit_check`).
_LENGTH_CHECK_PREFIX = "__LU_LEN_"
_INTEGER_CHECK_PREFIX = "__LU_INT_"
_DATETIME_CHECK_PREFIX = "__LU_DT_"
#: The range of each binary integer type.
_INTEGER_RANGE = {
    "SMALLINT": (-32768, 32767),
    "INTEGER": (-2147483648, 2147483647),
    "INT": (-2147483648, 2147483647),
    "BIGINT": (-9223372036854775808, 9223372036854775807),
}
_LENGTH_RE = re.compile(r"\(\s*(\d+)\s*\)")
#: The datetime column types and the function that checks a value.
_DATETIME_CHECKS = {
    "DATE": "__LU_VALID_DATE",
    "TIME": "__LU_VALID_TIME",
    "TIMESTAMP": "__LU_VALID_TIMESTAMP",
}


def _char_length(db2_type: str) -> tuple[str, int] | None:
    """``(CHAR or VARCHAR, length)`` of a character column."""
    words = db2_type.upper().split("(", 1)[0].split()
    if not words:
        return None
    base = words[0]
    if base in ("CHAR", "CHARACTER"):
        varying = len(words) > 1 and words[1] == "VARYING"
        kind = "VARCHAR" if varying else "CHAR"
    elif base == "VARCHAR":
        kind = "VARCHAR"
    else:
        return None
    length = _LENGTH_RE.search(db2_type)
    if length is None:
        return (kind, 1) if kind == "CHAR" else None
    return kind, int(length.group(1))


def _limit_check(col: DdlColumn) -> str:
    """The CHECKs holding *col* to its type's limits, as Db2 refuses a value
    beyond them: a string longer than the column once its trailing blanks
    are cut (-302 / -404), a binary integer out of range (-302 / -406), a
    date, time or timestamp that is no valid one (-181)."""
    name = col.name.upper()
    base = col.data_type.upper().split("(", 1)[0].strip()
    char = _char_length(col.data_type)
    if char is not None:
        return (
            f' CONSTRAINT "{_LENGTH_CHECK_PREFIX}{name}"'
            f" CHECK (TYPEOF(\"{name}\") <> 'text'"
            f" OR LENGTH(RTRIM(\"{name}\", ' ')) <= {char[1]})"
        )
    if base in _INTEGER_RANGE:
        low, high = _INTEGER_RANGE[base]
        return (
            f' CONSTRAINT "{_INTEGER_CHECK_PREFIX}{name}"'
            f" CHECK (TYPEOF(\"{name}\") NOT IN ('integer', 'real')"
            f' OR ("{name}" >= {low} AND "{name}" <= {high}))'
        )
    if base in _DATETIME_CHECKS:
        return (
            f' CONSTRAINT "{_DATETIME_CHECK_PREFIX}{name}"'
            f' CHECK ("{name}" IS NULL OR {_DATETIME_CHECKS[base]}("{name}"))'
        )
    return ""


#: SQLite's names for a row's own id. A declared column of the same name
#: hides one, so the triggers use the first the table leaves free.
_ROW_ID_ALIASES = ("rowid", "_rowid_", "oid")


def _column_norm_rule(col: DdlColumn) -> tuple[str, str, str, bool] | None:
    """Return ``(col_name, when_cond, set_expr, is_decimal)`` for a column
    needing post-write DATE/TIME/TIMESTAMP ISO normalization, CHAR/VARCHAR
    padding/trimming, or DECIMAL scale normalization, or ``None``."""
    name = col.name.upper()
    new = f'NEW."{name}"'
    base = col.data_type.upper().split("(", 1)[0].strip()
    if base in _DATETIME_CHECKS:
        iso = f"__LU_ISO_{base}({new})"
        cond = f"TYPEOF({new}) = 'text' AND {iso} <> {new}"
        return (
            name,
            f"({cond})",
            f"CASE WHEN {cond} THEN {iso} ELSE {new} END",
            False,
        )
    char = _char_length(col.data_type)
    if char is not None:
        kind, length = char
        if kind == "CHAR":
            cond = f"TYPEOF({new}) = 'text' AND LENGTH({new}) <> {length}"
            fixed = f"SUBSTR({new} || '{' ' * length}', 1, {length})"
        else:
            cond = f"TYPEOF({new}) = 'text' AND LENGTH({new}) > {length}"
            fixed = f"SUBSTR({new}, 1, {length})"
        return (
            name,
            f"({cond})",
            f"CASE WHEN {cond} THEN {fixed} ELSE {new} END",
            False,
        )
    shape = _decimal_shape(col.data_type)
    if shape is not None:
        fixed = f"__LU_TO_SCALE({new}, {shape[0]}, {shape[1]})"
        return name, f"({new} IS NOT {fixed})", fixed, True
    return None


def _table_triggers(table: DdlTable, sqlite_name: str) -> list[str]:
    """Emit at most two consolidated triggers (``AFTER INSERT`` and
    ``AFTER UPDATE OF ...``) normalizing all CHAR, VARCHAR, and DECIMAL
    columns of *table* in a single ``UPDATE``."""
    rules = [
        rule for col in table.columns if (rule := _column_norm_rule(col)) is not None
    ]
    if not rules:
        return []
    declared = {col.name.upper() for col in table.columns}
    row_id = next((a for a in _ROW_ID_ALIASES if a.upper() not in declared), None)
    if row_id is None:
        if any(r[3] for r in rules):
            raise UnsupportedDdl(
                f"{table.name}: a table with columns named ROWID, _ROWID_ and "
                "OID leaves the SQLite emulation no way to name one row"
            )
        return []
    when = " OR ".join(r[1] for r in rules)
    sets = ", ".join(f'"{r[0]}" = {r[2]}' for r in rules)
    update_cols = ", ".join(f'"{r[0]}"' for r in rules)
    return [
        f'CREATE TRIGGER IF NOT EXISTS "__LU_NORM.{sqlite_name}.INSERT" '
        f'AFTER INSERT ON "{sqlite_name}" WHEN {when} '
        f'BEGIN UPDATE "{sqlite_name}" SET {sets} '
        f"WHERE {row_id} = NEW.{row_id}; END",
        f'CREATE TRIGGER IF NOT EXISTS "__LU_NORM.{sqlite_name}.UPDATE" '
        f'AFTER UPDATE OF {update_cols} ON "{sqlite_name}" WHEN {when} '
        f'BEGIN UPDATE "{sqlite_name}" SET {sets} '
        f"WHERE {row_id} = NEW.{row_id}; END",
    ]


def _table_sqlite_name(ddl_name: str, existing: set[str]) -> str:
    """A SQLite name no other table has: the short name, then the schema
    joined to it, then that with a number (`BANK.ACCOUNT`, `AUDIT.ACCOUNT`
    and a table really called `AUDIT__ACCOUNT` are three tables)."""
    schema, _, short = ddl_name.upper().rpartition(".")
    candidates = [short] + ([f"{schema}__{short}"] if schema else [])
    for name in candidates:
        if name not in existing:
            return name
    base = candidates[-1]
    number = 2
    while f"{base}__{number}" in existing:
        number += 1
    return f"{base}__{number}"


def _build_create_table_sql(
    table: DdlTable, sqlite_name: str, schema_map: Mapping[str, str]
) -> str:
    defs: list[str] = []
    for col in table.columns:
        col_type = _sqlite_type(col.data_type)
        nullable = "" if col.nullable else " NOT NULL"
        default = _sqlite_default(col, col_type)
        check = _decimal_check(col) + _limit_check(col)
        collate = " COLLATE EBCDIC" if _is_character(col.data_type) else ""
        defs.append(
            f'"{col.name.upper()}" {col_type}{collate}{nullable}{default}{check}'
        )
    if table.primary_key:
        cols = ", ".join(f'"{c.upper()}"' for c in table.primary_key)
        defs.append(f"PRIMARY KEY ({cols})")
    for uniq in table.unique_keys:
        cols = ", ".join(f'"{c.upper()}"' for c in uniq)
        defs.append(f"UNIQUE ({cols})")
    for fk in table.foreign_keys:
        cols = ", ".join(f'"{c.upper()}"' for c in fk.get("columns", ()))
        ref_raw = str(fk.get("references", "")).upper()
        ref_table = schema_map.get(ref_raw, ref_raw.rpartition(".")[2] or ref_raw)
        ref_cols = fk.get("ref_columns") or ()
        ref_part = (
            f"({', '.join(f'{chr(34)}{c.upper()}{chr(34)}' for c in ref_cols)})"
            if ref_cols
            else ""
        )
        if cols and ref_table:
            defs.append(f'FOREIGN KEY ({cols}) REFERENCES "{ref_table}" {ref_part}')
    return f'CREATE TABLE IF NOT EXISTS "{sqlite_name}" ({", ".join(defs)})'


# ---------------------------------------------------------------------------
# DB2 scalar UDFs for SQLite
# ---------------------------------------------------------------------------


def _resolve_clock(current_date: str | None) -> _dt.datetime:
    return fixed_now(current_date)


def _exact_number(value: Any) -> int | float | None:
    """DEC(x): a whole number stays an integer (a float would round one
    past 15 digits)."""
    if value is None:
        return None
    if isinstance(value, int):
        return value
    text = str(value).strip()
    if re.fullmatch(r"[+-]?\d+", text):
        return int(text)
    return float(text)


#: Decimal places past which even a small value is taken as noise.
_MAX_SOUND_DECIMALS = 13


def _sound_decimals(value: float, precision: int, scale: int) -> int:
    """The decimal places of *value* that are not floating-point noise.

    Arithmetic on fixed-point values is exact (`db2_exact`), so this
    matters for what SQLite still computes itself: a statement the
    arithmetic rewriter could not follow, a FLOAT column, a function.
    Noise is relative to the operands, and a column's operands are as large
    as its whole digits allow: DECIMAL(9,2) leaves 7 sound decimals. A
    column of 14 or 15 digits leaves none past its scale, so the value's
    own size decides: the places wider than the gap to the next binary64
    number are sound. 1000000000000.059 is still cut to 1000000000000.05,
    and past 14 whole digits the number holds no third decimal at all."""
    by_column = FLOAT_DIGITS - (precision - scale) - 1
    if by_column > scale:
        return by_column
    by_value = math.floor(-math.log10(math.ulp(abs(value) or 1.0)))
    return max(scale, min(by_value, _MAX_SOUND_DECIMALS))


def _to_scale(value: Any, precision: Any, scale: Any) -> Any:
    """*value* as a DECIMAL(*precision*, *scale*) column stores it: it is
    rounded where floating-point noise starts (`_sound_decimals`), then
    the decimals past the scale are cut (Db2 truncates on assignment).
    Anything that is not a number is left for SQLite's own rules."""
    if isinstance(value, bool) or not isinstance(value, int | float):
        return value
    if isinstance(value, float) and not math.isfinite(value):
        return value
    number = Decimal(repr(value)) if isinstance(value, float) else Decimal(value)
    sound = _sound_decimals(float(value), int(precision), int(scale))
    with localcontext() as ctx:
        ctx.prec = 60  # a binary64 number has at most 17 significant digits
        clean = number.quantize(Decimal(1).scaleb(-sound), rounding=ROUND_HALF_EVEN)
        cut = clean.quantize(Decimal(1).scaleb(-int(scale)), rounding=ROUND_DOWN)
    if int(scale) == 0:
        return int(cut)
    return float(cut) + 0.0  # -0.0 + 0.0 is 0.0


def _digits_udf(val: Any) -> str | None:
    if val is None:
        return None
    return digits_text(val)


def _digits_scaled_udf(val: Any, precision: Any, scale: Any) -> str | None:
    return digits(val, int(precision), int(scale))


def _register_db2_functions(conn: sqlite3.Connection, current_date: str | None) -> None:
    def _value(*args: Any) -> Any:
        for item in args:
            if item is not None:
                return item
        return None

    def _strip(*args: Any) -> str | None:
        if not args or args[0] is None:
            return None
        text = str(args[0])
        mode = str(args[1]).upper() if len(args) >= 2 and args[1] else "B"
        chars = str(args[2]) if len(args) >= 3 and args[2] is not None else " "
        if mode in ("L", "LEADING"):
            return text.lstrip(chars)
        if mode in ("T", "TRAILING"):
            return text.rstrip(chars)
        return text.strip(chars)

    def _locate(*args: Any) -> int | None:
        if len(args) < 2 or args[0] is None or args[1] is None:
            return None
        start = max(int(args[2]) - 1, 0) if len(args) >= 3 and args[2] else 0
        pos = str(args[1]).find(str(args[0]), start)
        return pos + 1 if pos >= 0 else 0

    conn.create_function("VALUE", -1, _value)
    conn.create_function("DIGITS", 1, _digits_udf)
    conn.create_function(
        "__LU_DIGITS_SCALED", 3, _digits_scaled_udf, deterministic=True
    )
    conn.create_function("STRIP", -1, _strip)
    conn.create_function("LOCATE", -1, _locate)
    conn.create_function("UCASE", 1, lambda s: None if s is None else str(s).upper())
    conn.create_function("LCASE", 1, lambda s: None if s is None else str(s).lower())
    conn.create_function(
        "LEFT", 2, lambda s, n: None if s is None else str(s)[: int(n)]
    )
    conn.create_function(
        "RIGHT",
        2,
        lambda s, n: None if s is None else str(s)[-int(n) :] if int(n) > 0 else "",
    )
    conn.create_function("CHAR", 1, lambda v: None if v is None else str(v))
    register_date_functions(conn)
    conn.create_function("__LU_TO_SCALE", 3, _to_scale, deterministic=True)
    register_exact_arithmetic(conn)
    conn.create_function("DEC", 1, _exact_number)
    conn.create_function("DECIMAL", 1, _exact_number)
    conn.create_function("INT", 1, lambda v: None if v is None else int(float(v)))
    conn.create_function("INTEGER", 1, lambda v: None if v is None else int(float(v)))
    conn.create_function(
        "__LU_CURRENT_DATE",
        0,
        lambda: (
            f"{(dt := _resolve_clock(current_date)).year:04d}-{dt.month:02d}-{dt.day:02d}"
        ),
    )
    conn.create_function(
        "__LU_CURRENT_TIME",
        0,
        lambda: _resolve_clock(current_date).strftime("%H.%M.%S"),
    )
    conn.create_function(
        "__LU_CURRENT_TIMESTAMP",
        0,
        lambda: (
            f"{(dt := _resolve_clock(current_date)).year:04d}-{dt.month:02d}-{dt.day:02d}"
            f"-{dt.hour:02d}.{dt.minute:02d}.{dt.second:02d}.000000"
        ),
    )


# ---------------------------------------------------------------------------
# Stateful SQLite DB2 Engine
# ---------------------------------------------------------------------------


@dataclass
class _DeclaredCursor:
    name: str
    sql: str
    in_vars: tuple[tuple[str, str | None], ...]
    with_hold: bool = False
    raw_sql: str = ""


@dataclass
class _OpenCursor:
    name: str
    rows: list[tuple[Any, ...]]
    position: int = 0
    with_hold: bool = False


def _clear_udf_errors() -> None:
    """Clear thread-local UDF error flags before running a SQLite statement."""
    clear_range_error()
    clear_divide_error()
    clear_duration_error()
    clear_datetime_error()


def _udf_error_sqlcode(
    range_err: bool,
    divide_err: bool,
    duration_err: bool,
    datetime_err: bool,
) -> int | None:
    if range_err:
        return SQLCODE_NUMERIC_RANGE  # DECIMAL(x, p, s) with x too big
    if divide_err:
        return SQLCODE_DIVIDE_BY_ZERO
    if duration_err:
        return SQLCODE_DATETIME_ARITHMETIC
    if datetime_err:
        return SQLCODE_DATETIME_INVALID
    return None


def _map_sqlite_error(exc: sqlite3.Error, kind: str, bound: bool = False) -> int:
    """The SQLCODE of a SQLite error; *bound* when the statement sent host
    variables (a value too long or too big from one is -302, from the
    statement's own text -404 / -406)."""
    range_err = take_range_error()
    divide_err = take_divide_error()
    duration_err = take_duration_error()
    datetime_err = take_datetime_error()
    msg = str(exc).lower()
    if "check constraint failed" in msg:
        limit = _limit_sqlcode(msg, bound)
        if limit is not None:
            return limit
    if "unique constraint failed" in msg or "primary key" in msg:
        return SQLCODE_DUPLICATE_KEY
    if "foreign key constraint failed" in msg:
        return SQLCODE_FK_DELETE_VIOLATION if kind == "DELETE" else SQLCODE_FK_VIOLATION
    if "not null constraint failed" in msg:
        return SQLCODE_NOT_NULL
    if "user-defined function raised exception" in msg:
        udf_code = _udf_error_sqlcode(range_err, divide_err, duration_err, datetime_err)
        if udf_code is not None:
            return udf_code
    if "no such table" in msg:
        return SQLCODE_NO_SUCH_TABLE
    if "no such column" in msg:
        return SQLCODE_NO_SUCH_COLUMN
    return SQLCODE_UNTRANSLATABLE


def _limit_sqlcode(msg: str, bound: bool) -> int | None:
    """The SQLCODE of a failed column-limit CHECK (`_limit_check`, `_decimal_check`)."""
    if _LENGTH_CHECK_PREFIX.lower() in msg:
        return SQLCODE_HOST_VALUE_TOO_LARGE if bound else SQLCODE_STRING_TOO_LONG
    if _INTEGER_CHECK_PREFIX.lower() in msg:
        return SQLCODE_HOST_VALUE_TOO_LARGE if bound else SQLCODE_NUMERIC_RANGE
    if _DATETIME_CHECK_PREFIX.lower() in msg:
        return SQLCODE_DATETIME_INVALID
    if _DECIMAL_CHECK_PREFIX.lower() in msg:
        return SQLCODE_NUMERIC_RANGE
    return None


def _limit_sqlstate(message: str) -> str:
    """22003 for a failed binary-integer limit CHECK (a number too big,
    whose -302 would otherwise read as 22001, a string too long)."""
    if _INTEGER_CHECK_PREFIX.lower() in message.lower():
        return "22003"
    return ""


#: ``AVG(col)`` / ``AVG(DISTINCT t.col)`` over one column.
_AVG_RE = re.compile(
    r'\bAVG\s*\(\s*(DISTINCT\s+)?((?:"?[A-Z0-9_#@$]+"?\.)?"?[A-Z0-9_#@$]+"?)\s*\)',
    re.IGNORECASE,
)


_QUOTED_TEXT = re.compile(r"('(?:[^']|'')*')")


def _split_qual_col(column: str) -> tuple[str, str]:
    """Split a possibly qualified, possibly double-quoted column reference into
    ``(qualifier, name)`` (both unquoted and upper-cased)."""
    text = column.strip()
    parts: list[str] = []
    idx = 0
    while idx < len(text):
        if text[idx] == '"':
            end = _skip_quoted(text, idx)
            parts.append(_unquote_ident(text[idx : end + 1]))
            idx = end + 1
            while idx < len(text) and text[idx] in " .":
                idx += 1
        else:
            dot = text.find(".", idx)
            if dot < 0:
                parts.append(text[idx:].strip().upper())
                break
            parts.append(text[idx:dot].strip().upper())
            idx = dot + 1
    if not parts:
        return "", ""
    return ("", parts[0]) if len(parts) == 1 else (parts[-2], parts[-1])


def _resolve_column_flag_opt(
    column: str,
    tables: Mapping[str, str],
    columns: Mapping[str, Mapping[str, bool]],
) -> bool | None:
    """Resolve a boolean column property in *tables*, returning ``None`` when
    neither qualifier nor column appears in *tables* (e.g. a correlated outer
    reference)."""
    qualifier, name = _split_qual_col(column)
    if not name:
        return None
    if qualifier:
        table = tables.get(qualifier)
        if table is not None and table in columns:
            return columns[table].get(name, False)
        return None
    found = [
        columns[t][name] for t in set(tables.values()) if name in columns.get(t, {})
    ]
    if not found:
        return None
    return len(set(found)) == 1 and found[0]


def _resolve_column_flag(
    column: str,
    tables: Mapping[str, str],
    columns: Mapping[str, Mapping[str, bool]],
) -> bool:
    """Resolve a boolean column property (integer / decimal / datetime) across
    *tables* (name or alias -> SQLite table name), handling qualified, aliased,
    quoted, multi-schema, and CTE-qualified references."""
    return bool(_resolve_column_flag_opt(column, tables, columns))


def _integer_averages(sql: str, columns: Mapping[str, Mapping[str, bool]]) -> str:
    """*sql* with each ``AVG`` of a binary integer column cut to an integer,
    as Db2 types it (the average of 7, 7 and 2 is 5, not 5.33). The column
    is looked up in the tables the statement reads, through their aliases
    (*columns*: table -> column -> is a binary integer); a bare name two of
    them hold, or none, is left alone. A string literal (``'AVG(V)'``) is
    left as it is."""
    tables = _statement_tables(_QUOTED_TEXT.sub("''", sql))

    def _cut(match: re.Match[str]) -> str:
        if not _resolve_column_flag(match.group(2), tables, columns):
            return match.group(0)
        return f"CAST({match.group(0)} AS INTEGER)"

    pieces = _QUOTED_TEXT.split(sql)
    return "".join(
        piece if index % 2 else _AVG_RE.sub(_cut, piece)
        for index, piece in enumerate(pieces)
    )


_SQL_IDENT_PAT = r'(?:"(?:[^"]|"")+"|[A-Za-z0-9_#@$]+)'
_FROM_ITEM_TOKEN_RE = re.compile(rf"\(\)|{_SQL_IDENT_PAT}(?:\.{_SQL_IDENT_PAT})?")
_UPDATE_TABLE_RE = re.compile(
    rf"\bUPDATE\s+({_SQL_IDENT_PAT}(?:\.{_SQL_IDENT_PAT})?)"
    rf"(?:\s+(?:AS\s+)?(?!(?:SET|WHERE)\b)({_SQL_IDENT_PAT}))?",
    re.IGNORECASE,
)
_JOIN = re.compile(
    r"(?<![A-Za-z0-9_#$@])(?:NATURAL\s+)?(?:(?:INNER|LEFT|RIGHT|FULL|CROSS)\s+)?"
    r"(?:OUTER\s+)?JOIN(?![A-Za-z0-9_#$@])",
    re.IGNORECASE,
)
_SUBQUERY_START_RE = re.compile(r"\s*(?:SELECT|WITH)\b", re.IGNORECASE)
_SUBQ_PLACEHOLDER_RE = re.compile(r"__LU_SUBQ_(\d+)__")
_SET_OP_KW_RE = re.compile(
    r"(?<![A-Za-z0-9_#$@])(?:UNION|EXCEPT|INTERSECT)(?:\s+(?:ALL|DISTINCT))?"
    r"(?![A-Za-z0-9_#$@])",
    re.IGNORECASE,
)
_FROM_STOP_KEYWORDS = frozenset(
    {
        "WHERE",
        "GROUP",
        "ORDER",
        "HAVING",
        "UNION",
        "FETCH",
        "FOR",
        "WITH",
        "EXCEPT",
        "INTERSECT",
        "LIMIT",
        "OFFSET",
        "SET",
        "INTO",
        "VALUES",
    }
)


@dataclass(frozen=True)
class _ColType:
    """One projected column of a query block in positional order."""

    name: str | None
    is_dec: bool
    is_dt: bool


@dataclass(frozen=True)
class _ChildSubquery:
    """An immediate ``(SELECT ...)`` / ``(WITH ...)`` child of a query block."""

    index: int
    open_idx: int
    close_idx: int
    inner_sql: str
    param_offset: int
    q_count: int

    @property
    def placeholder(self) -> str:
        return f"__LU_SUBQ_{self.index}__"


@dataclass(frozen=True)
class _BlockContext:
    """Read-only context threaded through recursive query-block rewrites."""

    literals: list[str]
    is_datetime_param: Callable[[int], bool] | None


@dataclass(frozen=True)
class _ScopeCols:
    """Decimal/datetime column maps plus positional projections for CTEs and
    derived tables in the current query scope."""

    dec: Mapping[str, Mapping[str, bool]]
    dt: Mapping[str, Mapping[str, bool]]
    projs: Mapping[str, Sequence[_ColType]] = field(default_factory=dict)


def _word_end(text: str, start: int) -> int:
    idx = start
    while idx < len(text) and _is_word_char(text[idx]):
        idx += 1
    return idx


def _collapse_parens(sql: str) -> str:
    """Replace each depth-0 parenthesized group ``(...)`` with `` () ``,
    preserving quoted strings/identifiers so depth-0 ``UPDATE`` targets stay
    intact while subquery and CTE internals are hidden."""
    out: list[str] = []
    idx = 0
    while idx < len(sql):
        ch = sql[idx]
        if ch in ("'", '"'):
            end = _skip_quoted(sql, idx)
            out.append(sql[idx : end + 1])
            idx = end + 1
        elif ch == "(":
            close = _closing_paren(sql, idx)
            if close < 0:
                out.append(sql[idx:])
                break
            out.append(" () ")
            idx = close + 1
        else:
            out.append(ch)
            idx += 1
    return "".join(out)


def _find_depth0_from_stop(sql: str, start: int) -> int:
    """Index where a depth-0 ``FROM`` clause ends."""
    idx = start
    while idx < len(sql):
        ch = sql[idx]
        if ch in ("'", '"'):
            idx = _skip_quoted(sql, idx) + 1
        elif ch == "(":
            close = _closing_paren(sql, idx)
            idx = close + 1 if close >= 0 else len(sql)
        elif ch in (")", ";"):
            return idx
        elif _is_word_char(ch):
            end = _word_end(sql, idx)
            if sql[idx:end].upper() in _FROM_STOP_KEYWORDS:
                return idx
            idx = end
        else:
            idx += 1
    return len(sql)


def _depth0_from_clauses(sql: str) -> list[str]:
    """Extract uncollapsed depth-0 ``FROM`` clause texts from *sql*."""
    clauses: list[str] = []
    idx = 0
    while idx < len(sql):
        ch = sql[idx]
        if ch in ("'", '"'):
            idx = _skip_quoted(sql, idx) + 1
        elif ch == "(":
            close = _closing_paren(sql, idx)
            idx = close + 1 if close >= 0 else len(sql)
        elif _keyword_at(sql, idx, "FROM"):
            stop = _find_depth0_from_stop(sql, idx + 4)
            clauses.append(sql[idx + 4 : stop].strip())
            idx = stop
        else:
            idx += 1
    return clauses


def _split_depth0_joins(clause: str) -> list[str]:
    """Split a ``FROM`` clause at depth-0 commas and ``JOIN`` keywords."""
    items: list[str] = []
    start = 0
    idx = 0
    while idx < len(clause):
        ch = clause[idx]
        if ch in ("'", '"'):
            idx = _skip_quoted(clause, idx) + 1
        elif ch == "(":
            close = _closing_paren(clause, idx)
            idx = close + 1 if close >= 0 else len(clause)
        elif ch == ",":
            items.append(clause[start:idx].strip())
            start = idx = idx + 1
        elif ch.isalpha() and (m := _JOIN.match(clause, idx)) is not None:
            items.append(clause[start:idx].strip())
            start = idx = m.end()
        else:
            idx += 1
    tail = clause[start:].strip()
    if tail:
        items.append(tail)
    return items


def _strip_depth0_on_using(item: str) -> str:
    """Strip any trailing depth-0 ``ON ...`` or ``USING (...)`` from a join item."""
    idx = 0
    while idx < len(item):
        ch = item[idx]
        if ch in ("'", '"'):
            idx = _skip_quoted(item, idx) + 1
        elif ch == "(":
            close = _closing_paren(item, idx)
            idx = close + 1 if close >= 0 else len(item)
        elif _keyword_at(item, idx, "ON") or _keyword_at(item, idx, "USING"):
            return item[:idx].strip()
        else:
            idx += 1
    return item.strip()


def _extract_table_and_alias(item: str) -> tuple[str, str | None] | None:
    tokens = _FROM_ITEM_TOKEN_RE.findall(item)
    if not tokens or tokens[0] == "()":
        return None
    _, table = _split_qual_col(tokens[0])
    if not table:
        return None
    aliases = [t for t in tokens[1:] if t.upper() != "AS" and t != "()"]
    alias = _unquote_ident(aliases[0]) if aliases else None
    return table, alias


def _extract_trailing_alias(tail: str) -> str | None:
    """Extract an optional ``[AS] <alias>`` from *tail* after a ``(...)`` item."""
    tokens = _FROM_ITEM_TOKEN_RE.findall(tail)
    aliases = [t for t in tokens if t.upper() != "AS" and t != "()"]
    return _unquote_ident(aliases[0]) if aliases else None


def _collect_paren_from_item(item: str, found: dict[str, str]) -> None:
    """Handle a parenthesized ``FROM`` item: either a (possibly nested)
    derived-table placeholder ``((__LU_SUBQ_k__)) [AS] alias`` or a
    parenthesized ``JOIN`` group."""
    close = _closing_paren(item, 0)
    if close <= 0:
        return
    inner = item[1:close]
    unwrapped = _unwrap_outer_parens(inner)
    if _SUBQ_PLACEHOLDER_RE.fullmatch(unwrapped) is not None:
        alias = _extract_trailing_alias(item[close + 1 :])
        found[alias or unwrapped] = unwrapped
    elif _SUBQUERY_START_RE.match(item, 1) is None:
        _collect_from_tables(inner, found)


def _collect_from_tables(clause: str, found: dict[str, str]) -> None:
    """Populate *found* (exposed name/alias -> table) from a ``FROM`` clause,
    recursively unwrapping parenthesized ``JOIN`` groups and derived tables."""
    for raw in _split_depth0_joins(clause):
        item = _strip_depth0_on_using(raw)
        if not item:
            continue
        if item.startswith("("):
            _collect_paren_from_item(item, found)
            continue
        parsed = _extract_table_and_alias(item)
        if parsed is None:
            continue
        table, alias = parsed
        found[alias or table] = table


def _scope_tables(sql: str) -> dict[str, str]:
    """Depth-0 table/alias map of the current query block (unwrapping
    parenthesized ``JOIN`` groups while ignoring nested subqueries)."""
    found: dict[str, str] = {}
    for clause in _depth0_from_clauses(sql):
        _collect_from_tables(clause, found)
    for match in _UPDATE_TABLE_RE.finditer(_collapse_parens(sql)):
        _, table = _split_qual_col(match.group(1))
        if table:
            if match.group(2):
                found[_unquote_ident(match.group(2))] = table
            else:
                found.setdefault(table, table)
    return found


def _statement_tables(sql: str) -> dict[str, str]:
    """Name or alias -> table, upper case, across depth-0 and nested
    parenthesized ``FROM`` / ``UPDATE`` clauses (used by ``_integer_averages``)."""
    found = _scope_tables(sql)
    idx = 0
    while idx < len(sql):
        ch = sql[idx]
        if ch in ("'", '"'):
            idx = _skip_quoted(sql, idx) + 1
            continue
        if ch == "(":
            close = _closing_paren(sql, idx)
            if close < 0:
                break
            for key, val in _statement_tables(sql[idx + 1 : close]).items():
                found.setdefault(key, val)
            idx = close + 1
            continue
        idx += 1
    return found


_CTE_SELECT_HEAD_RE = re.compile(
    r"^\s*SELECT\s+(?:(?:DISTINCT|ALL)\s+)?", re.IGNORECASE
)
_CTE_VALUES_HEAD_RE = re.compile(r"^\s*VALUES(?:\s+|\s*(?=\())", re.IGNORECASE)
_CTE_PROJ_STOP_KEYWORDS = frozenset({"FROM", "UNION", "EXCEPT", "INTERSECT"})
_TRAILING_IDENT_RE = re.compile(rf"(?P<ident>{_SQL_IDENT_PAT})\s*$")
_COL_ONLY_RE = re.compile(rf"^{_SQL_IDENT_PAT}(?:\.{_SQL_IDENT_PAT})*$")
_NON_ALIAS_KEYWORDS = frozenset(
    {
        "END",
        "NULL",
        "TRUE",
        "FALSE",
        "ASC",
        "DESC",
        "AND",
        "OR",
        "NOT",
        "IS",
        "IN",
        "BETWEEN",
        "LIKE",
        "ELSE",
        "THEN",
        "WHEN",
        "CASE",
    }
)
_PRE_ALIAS_NON_VALUE = frozenset(
    {
        "CASE",
        "WHEN",
        "THEN",
        "ELSE",
        "NOT",
        "AND",
        "OR",
        "IN",
        "IS",
        "DISTINCT",
        "ALL",
        "BETWEEN",
        "LIKE",
    }
)


def _split_depth0_commas(text: str) -> list[str]:
    items: list[str] = []
    start = 0
    idx = 0
    while idx < len(text):
        ch = text[idx]
        if ch in ("'", '"'):
            idx = _skip_quoted(text, idx) + 1
            continue
        if ch == "(":
            close = _closing_paren(text, idx)
            idx = close + 1 if close >= 0 else len(text)
            continue
        if ch == ",":
            items.append(text[start:idx].strip())
            start = idx + 1
        idx += 1
    tail = text[start:].strip()
    if tail:
        items.append(tail)
    return items


def _find_depth0_select_end(body: str, start: int) -> int:
    idx = start
    while idx < len(body):
        ch = body[idx]
        if ch in ("'", '"'):
            idx = _skip_quoted(body, idx) + 1
            continue
        if ch == "(":
            close = _closing_paren(body, idx)
            idx = close + 1 if close >= 0 else len(body)
            continue
        if any(_keyword_at(body, idx, kw) for kw in _CTE_PROJ_STOP_KEYWORDS):
            return idx
        idx += 1
    return len(body)


def _find_trailing_depth0_as(item: str) -> tuple[str, str] | None:
    """If *item* ends with a depth-0 ``AS <ident>``, return ``(expr, alias)``."""
    last_as: int | None = None
    idx = 0
    while idx < len(item):
        ch = item[idx]
        if ch in ("'", '"'):
            idx = _skip_quoted(item, idx) + 1
            continue
        if ch == "(":
            close = _closing_paren(item, idx)
            idx = close + 1 if close >= 0 else len(item)
            continue
        if _keyword_at(item, idx, "AS"):
            last_as = idx
            idx += 2
            continue
        idx += 1
    if last_as is None:
        return None
    tail = item[last_as + 2 :].strip()
    if re.fullmatch(_SQL_IDENT_PAT, tail):
        return item[:last_as].strip(), _unquote_ident(tail)
    return None


def _split_projection_alias(item: str) -> tuple[str, str | None]:
    """Split a SELECT projection item into ``(expr, output_col_name)``."""
    text = item.strip()
    as_split = _find_trailing_depth0_as(text)
    if as_split is not None:
        return as_split
    m = _TRAILING_IDENT_RE.search(text)
    if m is not None and m.start() > 0 and text[m.start() - 1].isspace():
        expr_part = text[: m.start()].rstrip()
        raw_alias = m.group("ident")
        alias = _unquote_ident(raw_alias)
        prev_word = expr_part.rsplit(None, 1)[-1].upper() if expr_part else ""
        if (
            expr_part
            and (expr_part[-1] in ')"?' or _is_word_char(expr_part[-1]))
            and prev_word not in _PRE_ALIAS_NON_VALUE
            and (raw_alias.startswith('"') or alias not in _NON_ALIAS_KEYWORDS)
        ):
            return expr_part, alias
    if _COL_ONLY_RE.match(text) and not text.startswith("__LU_"):
        _, col = _split_qual_col(text)
        return text, col or None
    return text, None


def _find_child_subqueries(sql: str, param_offset: int) -> list[_ChildSubquery]:
    """Find immediate ``(SELECT ...)`` / ``(WITH ...)`` child subqueries at
    any non-subquery parenthesis depth, recording exact ``?`` offsets."""
    children: list[_ChildSubquery] = []
    param_cursor = param_offset
    idx = 0
    while idx < len(sql):
        ch = sql[idx]
        if ch in ("'", '"'):
            idx = _skip_quoted(sql, idx) + 1
            continue
        if ch == "?":
            param_cursor += 1
            idx += 1
            continue
        if ch == "(" and _SUBQUERY_START_RE.match(sql, idx + 1) is not None:
            close = _closing_paren(sql, idx)
            if close > idx:
                inner = sql[idx + 1 : close]
                q_count = count_unquoted_params(inner)
                children.append(
                    _ChildSubquery(
                        index=len(children),
                        open_idx=idx,
                        close_idx=close,
                        inner_sql=inner,
                        param_offset=param_cursor,
                        q_count=q_count,
                    )
                )
                param_cursor += q_count
                idx = close + 1
                continue
        idx += 1
    return children


def _mask_child_subqueries(sql: str, children: Sequence[_ChildSubquery]) -> str:
    """Replace each child subquery span with its ``__LU_SUBQ_i__`` token."""
    if not children:
        return sql
    parts: list[str] = []
    cursor = 0
    for child in children:
        parts.append(sql[cursor : child.open_idx])
        parts.append(child.placeholder)
        cursor = child.close_idx + 1
    parts.append(sql[cursor:])
    return "".join(parts)


def _unmask_subqueries(sql: str, rewritten: Mapping[int, str]) -> str:
    """Replace ``__LU_SUBQ_i__`` placeholders with ``(<rewritten[i]>)`` in one pass."""
    if not rewritten:
        return sql
    return _SUBQ_PLACEHOLDER_RE.sub(
        lambda m: (
            f"({rewritten[idx]})"
            if (idx := int(m.group(1))) in rewritten
            else m.group(0)
        ),
        sql,
    )


def _count_masked_params(text: str, subq_params: Mapping[int, int]) -> int:
    """Count ``?`` in *text* outside quotes, including those inside ``__LU_SUBQ_i__``."""
    count = count_unquoted_params(text)
    if subq_params and "__LU_SUBQ_" in text:
        for match in _SUBQ_PLACEHOLDER_RE.finditer(text):
            count += subq_params.get(int(match.group(1)), 0)
    return count


def _split_depth0_set_ops(sql: str) -> list[tuple[str, str]] | None:
    """Split *sql* at depth-0 ``UNION``/``EXCEPT``/``INTERSECT`` operators
    into ``[(sep_before, branch_sql), ...]``, or ``None`` if single branch."""
    branches: list[tuple[str, str]] = []
    prev_sep = ""
    start = 0
    idx = 0
    while idx < len(sql):
        ch = sql[idx]
        if ch in ("'", '"'):
            idx = _skip_quoted(sql, idx) + 1
        elif ch == "(":
            close = _closing_paren(sql, idx)
            idx = close + 1 if close >= 0 else len(sql)
        elif ch.isalpha() and (m := _SET_OP_KW_RE.match(sql, idx)) is not None:
            branches.append((prev_sep, sql[start:idx]))
            prev_sep = m.group(0)
            start = idx = m.end()
        else:
            idx += 1
    if not branches:
        return None
    branches.append((prev_sep, sql[start:]))
    return branches


def _table_col_types(table: str, cols: _ScopeCols) -> list[_ColType]:
    """Return ordered projected column types for one table/CTE/derived table."""
    if table in cols.projs:
        return list(cols.projs[table])
    dec_t = cols.dec.get(table, {})
    dt_t = cols.dt.get(table, {})
    return [
        _ColType(name=col, is_dec=dec_t.get(col, False), is_dt=dt_t.get(col, False))
        for col in dict.fromkeys((*dec_t, *dt_t))
    ]


def _expand_star_projections(
    expr: str,
    tables: Mapping[str, str],
    cols: _ScopeCols,
) -> list[_ColType]:
    """Expand ``*`` or ``qual.*`` into ordered ``_ColType`` entries,
    preserving repeated tables in self-joins."""
    if expr == "*":
        out: list[_ColType] = []
        for table in tables.values():
            out.extend(_table_col_types(table, cols))
        return out
    qual = _unquote_ident(expr[:-2].strip())
    table = tables.get(qual, qual)
    return _table_col_types(table, cols)


def _apply_col_names(
    projections: Sequence[_ColType], col_names: tuple[str, ...]
) -> list[_ColType]:
    """Override projection names positionally with an explicit CTE column list."""
    if not col_names:
        return list(projections)
    out: list[_ColType] = []
    for idx, col in enumerate(projections):
        name = col_names[idx] if idx < len(col_names) else col.name
        out.append(_ColType(name=name, is_dec=col.is_dec, is_dt=col.is_dt))
    return out


def _merge_branch_projections(
    base: Sequence[_ColType], other: Sequence[_ColType]
) -> list[_ColType]:
    """Positionally OR-merge decimal/datetime flags across set-op branches."""
    out: list[_ColType] = []
    for idx, col in enumerate(base):
        if idx < len(other):
            out.append(
                _ColType(
                    name=col.name,
                    is_dec=col.is_dec or other[idx].is_dec,
                    is_dt=col.is_dt or other[idx].is_dt,
                )
            )
        else:
            out.append(col)
    return out


def _projections_to_maps(
    projections: Sequence[_ColType],
) -> tuple[dict[str, bool], dict[str, bool]]:
    """Convert named projections into ordered ``(dec_map, dt_map)`` dicts."""
    dec_map: dict[str, bool] = {}
    dt_map: dict[str, bool] = {}
    for col in projections:
        if col.name is not None:
            dec_map[col.name] = col.is_dec
            dt_map[col.name] = col.is_dt
    return dec_map, dt_map


def _make_block_checker(
    tables: Mapping[str, str],
    columns: Mapping[str, Mapping[str, bool]],
    scalar_flags: Mapping[str, bool] | None = None,
    fallback: Callable[[str], bool] | None = None,
) -> Callable[[str], bool]:
    """Build a column-flag checker for one query block with optional scalar
    subquery flags and immediate-parent fallback."""

    def _check(col: str) -> bool:
        if col.startswith("__LU_SUBQ_"):
            return bool(scalar_flags and scalar_flags.get(col, False))
        hit = _resolve_column_flag_opt(col, tables, columns)
        if hit is not None:
            return hit
        return bool(fallback and fallback(col))

    return _check


def _infer_values_row(
    row_exprs: Sequence[str],
    dec_checker: Callable[[str], bool],
    dt_checker: Callable[[str], bool],
    ctx: _BlockContext,
    subq_params: Mapping[int, int],
    param_cursor: int,
) -> tuple[list[_ColType], int]:
    row_proj: list[_ColType] = []
    for expr in row_exprs:
        is_dec = is_decimal_expression(expr, is_decimal_column=dec_checker)
        is_dt = is_datetime_expression(
            expr,
            ctx.literals,
            is_datetime_column=dt_checker,
            is_datetime_param=ctx.is_datetime_param,
            param_index=param_cursor,
            subq_params=subq_params,
        )
        row_proj.append(_ColType(name=None, is_dec=is_dec, is_dt=is_dt))
        param_cursor += _count_masked_params(expr, subq_params)
    return row_proj, param_cursor


def _infer_values_projections(
    rest: str,
    dec_checker: Callable[[str], bool],
    dt_checker: Callable[[str], bool],
    ctx: _BlockContext,
    subq_params: Mapping[int, int],
    param_offset: int,
) -> list[_ColType]:
    """Infer ordered column types from a ``VALUES (...), (...)`` block."""
    merged: list[_ColType] = []
    param_cursor = param_offset
    for raw_row in _split_depth0_commas(rest):
        row_item = raw_row.strip()
        if not row_item:
            continue
        if row_item.startswith("(") and (close := _closing_paren(row_item, 0)) > 0:
            row_exprs = _split_depth0_commas(row_item[1:close])
        else:
            row_exprs = [row_item]
        row_proj, param_cursor = _infer_values_row(
            row_exprs, dec_checker, dt_checker, ctx, subq_params, param_cursor
        )
        merged = row_proj if not merged else _merge_branch_projections(merged, row_proj)
    return merged


def _infer_block_projections(
    masked_rewritten: str,
    tables: Mapping[str, str],
    cols: _ScopeCols,
    dec_checker: Callable[[str], bool],
    dt_checker: Callable[[str], bool],
    ctx: _BlockContext,
    subq_params: Mapping[int, int],
    param_offset: int,
) -> list[_ColType]:
    """Infer ordered column types for a post-rewrite, child-masked SELECT or
    VALUES block."""
    if (vhead := _CTE_VALUES_HEAD_RE.match(masked_rewritten)) is not None:
        return _infer_values_projections(
            masked_rewritten[vhead.end() :],
            dec_checker,
            dt_checker,
            ctx,
            subq_params,
            param_offset,
        )
    head = _CTE_SELECT_HEAD_RE.match(masked_rewritten)
    if head is None:
        return []
    end = _find_depth0_select_end(masked_rewritten, head.end())
    projections: list[_ColType] = []
    param_cursor = param_offset
    for raw in _split_depth0_commas(masked_rewritten[head.end() : end]):
        item = raw.strip()
        if item == "*" or item.endswith(".*"):
            projections.extend(_expand_star_projections(item, tables, cols))
        else:
            expr, alias = _split_projection_alias(item)
            is_dec = is_decimal_expression(expr, is_decimal_column=dec_checker)
            is_dt = is_datetime_expression(
                expr,
                ctx.literals,
                is_datetime_column=dt_checker,
                is_datetime_param=ctx.is_datetime_param,
                param_index=param_cursor,
                subq_params=subq_params,
            )
            projections.append(_ColType(name=alias, is_dec=is_dec, is_dt=is_dt))
        param_cursor += _count_masked_params(item, subq_params)
    return projections


def _rewrite_single_block(
    masked: str,
    ctx: _BlockContext,
    cols: _ScopeCols,
    *,
    parent_dec: Callable[[str], bool] | None,
    parent_dt: Callable[[str], bool] | None,
    allow_bare_alias: bool,
    param_offset: int,
) -> tuple[str, list[_ColType]]:
    children = _find_child_subqueries(masked, param_offset)
    skeleton = _mask_child_subqueries(masked, children)
    tables = _scope_tables(skeleton)
    table_targets = set(tables.values())
    local_dec: dict[str, Mapping[str, bool]] = dict(cols.dec)
    local_dt: dict[str, Mapping[str, bool]] = dict(cols.dt)
    local_projs: dict[str, Sequence[_ColType]] = dict(cols.projs)
    rewritten_children: dict[int, str] = {}
    for child in children:
        if child.placeholder not in table_targets:
            continue
        sub_sql, sub_proj = _rewrite_query_block(
            child.inner_sql,
            ctx,
            _ScopeCols(local_dec, local_dt, local_projs),
            parent_dec=parent_dec,
            parent_dt=parent_dt,
            allow_bare_alias=True,
            param_offset=child.param_offset,
        )
        rewritten_children[child.index] = sub_sql
        local_dec[child.placeholder], local_dt[child.placeholder] = (
            _projections_to_maps(sub_proj)
        )
        local_projs[child.placeholder] = sub_proj
    local_cols = _ScopeCols(local_dec, local_dt, local_projs)
    child_dec = _make_block_checker(tables, local_dec, fallback=parent_dec)
    child_dt = _make_block_checker(tables, local_dt, fallback=parent_dt)
    scalar_dec: dict[str, bool] = {}
    scalar_dt: dict[str, bool] = {}
    for child in children:
        if child.index in rewritten_children:
            continue
        sub_sql, sub_proj = _rewrite_query_block(
            child.inner_sql,
            ctx,
            local_cols,
            parent_dec=child_dec,
            parent_dt=child_dt,
            allow_bare_alias=True,
            param_offset=child.param_offset,
        )
        rewritten_children[child.index] = sub_sql
        scalar_dec[child.placeholder] = bool(sub_proj and sub_proj[0].is_dec)
        scalar_dt[child.placeholder] = bool(sub_proj and sub_proj[0].is_dt)
    dec_checker = _make_block_checker(tables, local_dec, scalar_dec, parent_dec)
    dt_checker = _make_block_checker(tables, local_dt, scalar_dt, parent_dt)
    subq_params = {child.index: child.q_count for child in children}
    rewritten = rewrite_durations(
        skeleton,
        ctx.literals,
        is_datetime_column=dt_checker,
        is_datetime_param=ctx.is_datetime_param,
        allow_bare_alias=allow_bare_alias,
        param_offset=param_offset,
        subq_params=subq_params,
    )
    rewritten = rewrite_arithmetic(rewritten, is_decimal_column=dec_checker)
    projections = _infer_block_projections(
        rewritten,
        tables,
        local_cols,
        dec_checker,
        dt_checker,
        ctx,
        subq_params,
        param_offset,
    )
    return _unmask_subqueries(rewritten, rewritten_children), projections


def _rewrite_set_op_block(
    branches: Sequence[tuple[str, str]],
    ctx: _BlockContext,
    cols: _ScopeCols,
    *,
    parent_dec: Callable[[str], bool] | None,
    parent_dt: Callable[[str], bool] | None,
    param_offset: int,
    cte_self_name: str | None,
    cte_col_names: tuple[str, ...],
) -> tuple[str, list[_ColType]]:
    branch_dec: dict[str, Mapping[str, bool]] = dict(cols.dec)
    branch_dt: dict[str, Mapping[str, bool]] = dict(cols.dt)
    branch_projs: dict[str, Sequence[_ColType]] = dict(cols.projs)
    parts: list[str] = []
    merged: list[_ColType] = []
    param_cursor = param_offset
    for idx, (sep, branch_sql) in enumerate(branches):
        rewritten, proj = _rewrite_query_block(
            branch_sql,
            ctx,
            _ScopeCols(branch_dec, branch_dt, branch_projs),
            parent_dec=parent_dec,
            parent_dt=parent_dt,
            allow_bare_alias=True,
            param_offset=param_cursor,
        )
        parts.append(f"{sep}{rewritten}")
        param_cursor += count_unquoted_params(branch_sql)
        if idx == 0:
            merged = _apply_col_names(proj, cte_col_names)
        else:
            merged = _merge_branch_projections(merged, proj)
        if cte_self_name is not None:
            branch_dec[cte_self_name], branch_dt[cte_self_name] = _projections_to_maps(
                merged
            )
            branch_projs[cte_self_name] = merged
    return "".join(parts), merged


def _rewrite_with_block(
    masked: str,
    cte_defs: Sequence[_CteDef],
    main_start: int,
    ctx: _BlockContext,
    cols: _ScopeCols,
    *,
    parent_dec: Callable[[str], bool] | None,
    parent_dt: Callable[[str], bool] | None,
    allow_bare_alias: bool,
    param_offset: int,
    cte_self_name: str | None = None,
    cte_col_names: tuple[str, ...] = (),
) -> tuple[str, list[_ColType]]:
    aug_dec: dict[str, Mapping[str, bool]] = dict(cols.dec)
    aug_dt: dict[str, Mapping[str, bool]] = dict(cols.dt)
    aug_projs: dict[str, Sequence[_ColType]] = dict(cols.projs)
    out: list[str] = []
    cursor = 0
    param_cursor = param_offset
    for cte in cte_defs:
        prefix = masked[cursor : cte.body_start]
        out.append(prefix)
        param_cursor += count_unquoted_params(prefix)
        body = masked[cte.body_start : cte.body_end]
        rewritten_body, cte_proj = _rewrite_query_block(
            body,
            ctx,
            _ScopeCols(aug_dec, aug_dt, aug_projs),
            parent_dec=parent_dec,
            parent_dt=parent_dt,
            allow_bare_alias=True,
            param_offset=param_cursor,
            cte_self_name=cte.name,
            cte_col_names=cte.col_names,
        )
        aug_dec[cte.name], aug_dt[cte.name] = _projections_to_maps(cte_proj)
        aug_projs[cte.name] = cte_proj
        out.append(rewritten_body)
        param_cursor += count_unquoted_params(body)
        cursor = cte.body_end
    between = masked[cursor:main_start]
    out.append(between)
    param_cursor += count_unquoted_params(between)
    main_sql, main_proj = _rewrite_query_block(
        masked[main_start:],
        ctx,
        _ScopeCols(aug_dec, aug_dt, aug_projs),
        parent_dec=parent_dec,
        parent_dt=parent_dt,
        allow_bare_alias=allow_bare_alias,
        param_offset=param_cursor,
        cte_self_name=cte_self_name,
        cte_col_names=cte_col_names,
    )
    out.append(main_sql)
    return "".join(out), main_proj


def _rewrite_query_block(
    masked: str,
    ctx: _BlockContext,
    cols: _ScopeCols,
    *,
    parent_dec: Callable[[str], bool] | None = None,
    parent_dt: Callable[[str], bool] | None = None,
    allow_bare_alias: bool = True,
    param_offset: int = 0,
    cte_self_name: str | None = None,
    cte_col_names: tuple[str, ...] = (),
) -> tuple[str, list[_ColType]]:
    if (parsed := _parse_cte_definitions(masked)) is not None:
        return _rewrite_with_block(
            masked,
            parsed[0],
            parsed[1],
            ctx,
            cols,
            parent_dec=parent_dec,
            parent_dt=parent_dt,
            allow_bare_alias=allow_bare_alias,
            param_offset=param_offset,
            cte_self_name=cte_self_name,
            cte_col_names=cte_col_names,
        )
    if (branches := _split_depth0_set_ops(masked)) is not None:
        return _rewrite_set_op_block(
            branches,
            ctx,
            cols,
            parent_dec=parent_dec,
            parent_dt=parent_dt,
            param_offset=param_offset,
            cte_self_name=cte_self_name,
            cte_col_names=cte_col_names,
        )
    rewritten, proj = _rewrite_single_block(
        masked,
        ctx,
        cols,
        parent_dec=parent_dec,
        parent_dt=parent_dt,
        allow_bare_alias=allow_bare_alias,
        param_offset=param_offset,
    )
    return rewritten, _apply_col_names(proj, cte_col_names)


def _rewrite_durations_and_arithmetic(
    masked: str,
    literals: list[str],
    *,
    decimal_columns: Mapping[str, Mapping[str, bool]] | None = None,
    datetime_columns: Mapping[str, Mapping[str, bool]] | None = None,
    is_datetime_param: Callable[[int], bool] | None = None,
    allow_bare_alias: bool = True,
    param_offset: int = 0,
) -> str:
    ctx = _BlockContext(literals=literals, is_datetime_param=is_datetime_param)
    cols = _ScopeCols(decimal_columns or {}, datetime_columns or {})
    rewritten, _ = _rewrite_query_block(
        masked,
        ctx,
        cols,
        allow_bare_alias=allow_bare_alias,
        param_offset=param_offset,
    )
    return rewritten


def _format_cell(value: Any) -> str:
    if value is None:
        return ""
    if isinstance(value, float) and value.is_integer():
        # A whole number keeps every digit it was written with (the
        # shortest text that reads back the same): 1e23 is 1 and 23 zeros.
        return str(int(Decimal(repr(value))))
    if isinstance(value, float) and math.isfinite(value):
        # Without the noise of floating-point arithmetic, and never in
        # exponent form: 110.05500000000001 is 110.055, 1e-05 is 0.00001.
        number = float_decimal(value)
        if number == number.to_integral_value():
            return str(int(number))
        return format(number, "f")
    return str(value)


def _bind_params(
    in_vars: Sequence[tuple[str, str | None]], host_vars: Mapping[str, Any]
) -> list[Any]:
    upper_vars = {k.upper(): v for k, v in host_vars.items()}
    params: list[Any] = []
    for var, ind in in_vars:
        if ind is not None:
            ind_val = upper_vars.get(ind)
            if ind_val is not None and _is_negative_indicator(ind_val):
                params.append(None)
                continue
        params.append(upper_vars.get(var))
    return params


_QUOTED = re.compile(r"'(?:[^']|'')*'")
_COLUMN = r'"?([A-Z0-9_#@$]+)"?'
_OP = r"(?:=|<>|!=|\^=|<=|>=|<|>)"
_BEFORE_PARAM = re.compile(
    rf"{_COLUMN}(?:\s+COLLATE\s+\w+)?\s*{_OP}\s*$"
    rf"|{_COLUMN}(?:\s+COLLATE\s+\w+)?\s+(?:NOT\s+)?BETWEEN\s+(?:\?(?:\s+COLLATE\s+\w+)?\s+AND\s+)?$",
    re.I,
)
_AFTER_PARAM = re.compile(rf"^(?:\s+COLLATE\s+\w+)?\s*{_OP}\s*{_COLUMN}", re.I)
_INSERT_COLUMNS = re.compile(
    r"^\s*INSERT\s+INTO\s+\S+\s*\(([^)]*)\)\s*VALUES\s*\(", re.I
)


def _param_columns(sql: str) -> list[str | None]:
    """For each ``?`` of translated *sql*, the column it is compared with
    or assigned to (``COL = ?``, ``? < COL``, ``COL BETWEEN ? AND ?``, an
    INSERT's column list), or None."""
    masked = _QUOTED.sub(lambda m: "'" + " " * (len(m[0]) - 2) + "'", sql)
    found: list[str | None] = []
    for match in re.finditer(r"\?", masked):
        before = _BEFORE_PARAM.search(
            masked[max(0, match.start() - 120) : match.start()]
        )
        after = _AFTER_PARAM.match(masked[match.end() : match.end() + 120])
        name = (before and (before[1] or before[2])) or (after and after[1]) or None
        found.append(name.upper() if name else None)
    insert = _INSERT_COLUMNS.match(masked)
    if insert:
        columns = [c.strip().strip('"').upper() for c in insert[1].split(",")]
        ordinal = 0  # the ? before this value: a literal takes none
        for i, value in enumerate(_values_list(masked[insert.end() :])):
            if value.strip() == "?" and i < len(columns) and ordinal < len(found):
                found[ordinal] = columns[i]
            ordinal += value.count("?")
    return found


def _values_list(text: str) -> list[str]:
    """The top-level items of a VALUES list, *text* starting after its
    ``(``: ``?, 'A', COALESCE(?, 0))`` gives three."""
    items, depth, begin = [], 0, 0
    for index, ch in enumerate(text):
        if ch == "(":
            depth += 1
        elif ch == ")":
            if depth == 0:
                items.append(text[begin:index])
                return items
            depth -= 1
        elif ch == "," and depth == 0:
            items.append(text[begin:index])
            begin = index + 1
    items.append(text[begin:])
    return items


#: A datetime literal compared with a column: ``D = '06/15/2025'``,
#: ``'06/15/2025' < D``, ``D BETWEEN '...' AND '...'`` (the translation may
#: have put ``COLLATE EBCDIC`` after each literal).
_LITERAL_AFTER = re.compile(
    rf"{_COLUMN}((?:\s+COLLATE\s+\w+)?\s*{_OP}\s*"
    rf"|(?:\s+COLLATE\s+\w+)?\s+(?:NOT\s+)?BETWEEN\s+)'((?:[^']|'')*)'"
    rf"(?:((?:\s+COLLATE\s+\w+)?\s+AND\s+)'((?:[^']|'')*)')?",
    re.I,
)
_LITERAL_BEFORE = re.compile(rf"'((?:[^']|'')*)'(\s*{_OP}\s*){_COLUMN}", re.I)


#: Names a statement gives columns of its own: ``expr AS D`` and an
#: implicit alias ``C D`` ending a select item.
_AS_NAME = re.compile(r'\bAS\s+"?([A-Z0-9_#@$]+)"?(?!\s*\()', re.I)
_IMPLICIT_ALIAS = re.compile(
    r'(?<=[A-Z0-9_#@$)\]])\s+"?([A-Z0-9_#@$]+)"?\s*(?=,|\bFROM\b)', re.I
)
#: The word before a candidate alias: after SELECT / DISTINCT / ALL the name
#: is the select item itself (``SELECT D FROM``), not an alias of one.
_WORD_BEFORE = re.compile(r"([A-Z0-9_#@$]+)\s*\Z", re.I)
_ITEM_START = frozenset({"SELECT", "DISTINCT", "ALL"})
#: A common table expression's column list: ``WITH R (D, E) AS (``.
_CTE_COLUMNS = re.compile(r"\b([A-Z0-9_#@$]+)\s*\(([^()]*)\)\s*AS\s*\(", re.I)


#: Derived column names -> the spans of the statement where the name is
#: still the physical column (a CTE's own body).
_Derived = dict[str, list[tuple[int, int]]]


def _defined_names(sql: str) -> _Derived:
    """The column names *sql* defines itself, when it derives columns
    (:func:`derives_columns`): comparing one with a literal does not prove
    the physical column's DATE / TIME type, so the literal stays as written.
    A name a CTE's column list gives is derived only outside that CTE's
    body: ``WITH R (D) AS (SELECT C FROM T WHERE D = ...)`` compares T's D."""
    if not derives_columns(sql):
        return {}
    # same length as *sql*, so spans found here are spans of *sql*
    plain = _LITERAL_TEXT.sub(lambda m: "'" + "~" * (len(m[0]) - 2) + "'", sql)
    names: _Derived = {m[1].upper(): [] for m in _AS_NAME.finditer(plain)}
    for m in _IMPLICIT_ALIAS.finditer(plain):
        if not _starts_item(plain, m.start()):
            names[m[1].upper()] = []
    # a delimited name's commas, blanks and dots split nothing
    named = _DELIMITED_NAME.sub(_flat_name, plain)
    renames: list[tuple[str, set[str], tuple[int, int]]] = []
    for m in _CTE_COLUMNS.finditer(named):
        body = (m.end(), _end_of_paren_body(named, m.end()))
        renamed = _renamed_cte_columns(m[2], named[m.end() :])
        renames.append((m[1].upper(), renamed, body))
    for cte, renamed, body in renames:
        for name in renamed:
            if names.get(name, None) == []:
                continue  # an alias: derived everywhere
            spans = names.setdefault(name, [])
            if _reads_only_physical(named[body[0] : body[1]], name, cte, renames):
                spans.append(body)
            elif not spans:
                names[name] = [(0, 0)]  # derived, no physical body yet
    return names


def _reads_only_physical(
    body: str,
    name: str,
    cte: str,
    renames: list[tuple[str, set[str], tuple[int, int]]],
) -> bool:
    """Whether a CTE body can only mean the physical column by *name*: it
    reads (FROM, JOIN or a FROM list) no other CTE that renames *name*:
    ``S (D) AS (SELECT ... FROM R WHERE D = ...)`` with ``R (D) AS
    (SELECT C ...)`` reads R's D, not the table's."""
    return not any(
        other != cte and name in renamed and _reads_table(body, other)
        for other, renamed, _ in renames
    )


_CLAUSE_WORD = re.compile(
    r"\b(SELECT|FROM|JOIN|WHERE|GROUP|HAVING|ORDER|ON|UNION|EXCEPT|INTERSECT)\b",
    re.I,
)


def _reads_table(body: str, table: str) -> bool:
    """Whether *body* reads *table*: after FROM or JOIN, or after a comma
    in a FROM list (``FROM T, C``), never a comma in a select list
    (``SELECT ID, C``)."""
    for match in re.finditer(
        rf"(\b(?:FROM|JOIN)\s+|,\s*){re.escape(table)}\b(?!\s*\()", body, re.I
    ):
        if not match.group(1).startswith(","):
            return True
        words = _CLAUSE_WORD.findall(body, 0, match.start())
        if words and words[-1].upper() in ("FROM", "JOIN"):
            return True
    return False


def _end_of_paren_body(text: str, start: int) -> int:
    """Where the parenthesis open just before *start* closes (the end of
    *text* when it never does)."""
    depth = 0
    for index in range(start, len(text)):
        if text[index] == "(":
            depth += 1
        elif text[index] == ")":
            if depth == 0:
                return index
            depth -= 1
    return len(text)


def _derived_at(derived: _Derived, column: str, at: int) -> bool:
    """Whether *column* at offset *at* names a derived column."""
    spans = derived.get(column.upper())
    if spans is None:
        return False
    return not any(start <= at < end for start, end in spans)


#: A delimited SQL name: ``"a,b"``, ``"x""y"``.
_DELIMITED_NAME = re.compile(r'"(?:[^"]|"")*"')


def _flat_name(m: re.Match[str]) -> str:
    """A delimited name with every character but a name character made
    ``~``: ``"a,b"`` is ``"a~b"``, one name the plain scans keep whole and
    no plain name equals (``"D.D"`` is not ``D_D``)."""
    return '"' + re.sub(r"[^A-Z0-9_#@$]", "~", m[0][1:-1], flags=re.I) + '"'


#: A select list's leading SELECT [DISTINCT | ALL].
_SELECT_HEAD = re.compile(r"\s*SELECT\s+(?:(?:DISTINCT|ALL)\s+)?", re.I)
#: A plain, possibly qualified, column name: ``D``, ``T.D``.
_PLAIN_COLUMN = re.compile(r'(?:"[^"]*"\.|[A-Z0-9_#@$]+\.)?"?([A-Z0-9_#@$]+)"?', re.I)


def _renamed_cte_columns(column_list: str, body: str) -> set[str]:
    """The names of a CTE column list that rename what its SELECT gives
    (*body* starts after ``AS (``): ``R (ID, D) AS (SELECT ID, D ...)``
    keeps T's own D, so a comparison inside the body or with R.D is still
    on the DATE column; ``R (D) AS (SELECT C ...)`` renames C. A body whose
    select list cannot be paired name by name renames every name."""
    names = [n.strip().strip('"').upper() for n in column_list.split(",")]
    names = [n for n in names if n]
    head = _SELECT_HEAD.match(body)
    items = _top_level_select_items(body[head.end() :]) if head else None
    if items is None or len(items) != len(names):
        return set(names)
    renamed = set()
    for name, item in zip(names, items, strict=True):
        plain = _PLAIN_COLUMN.fullmatch(item.strip())
        if plain is None or plain[1].upper() != name:
            renamed.add(name)
    return renamed


#: What splits a select list, and the delimited names that hide it.
_ITEM_TOKEN = re.compile(r'"(?:[^"]|"")*"|[(),]|\bFROM\b', re.I)


def _top_level_select_items(text: str) -> list[str] | None:
    """The items of a select list, *text* starting after SELECT, up to its
    top-level FROM; None when no FROM closes it."""
    items, depth, begin = [], 0, 0
    for m in _ITEM_TOKEN.finditer(text):
        token = m[0]
        if token.startswith('"'):
            continue  # a delimited name: "FROM" ends nothing
        if token == "(":
            depth += 1
        elif token == ")":
            depth -= 1
            if depth < 0:
                return None
        elif depth == 0 and token == ",":
            items.append(text[begin : m.start()])
            begin = m.end()
        elif depth == 0:
            items.append(text[begin : m.start()])
            return items
    return None


def _starts_item(sql: str, at: int) -> bool:
    """Whether the name at *at* opens its select item (follows SELECT,
    DISTINCT or ALL), so it is a column, not an implicit alias."""
    word = _WORD_BEFORE.search(sql, 0, at)
    return word is not None and word[1].upper() in _ITEM_START


_LITERAL_TEXT = re.compile(r"'(?:[^']|'')*'")


def _iso_literals(sql: str, kinds: Mapping[str, str | None]) -> str:
    """*sql* with each USA / EUR / JIS literal compared with a DATE, TIME or
    TIMESTAMP column written in ISO, as the stored values are (``_bind``
    does the same for host variables). A column of that name that is
    another type in some table (*kinds* None) is left alone."""

    defined = _defined_names(sql)

    def iso(column: str, literal: str, at: int) -> str:
        if _derived_at(defined, column, at):
            return literal
        kind = kinds.get(column.upper())
        return str(to_iso(kind, literal)) if kind else literal

    def after(m: re.Match[str]) -> str:
        column = m[1]
        text = f"{m[1]}{m[2]}'{iso(column, m[3], m.start())}'"
        if m[4] is None:
            return text
        if "BETWEEN" not in m[2].upper():
            # ``D = '...' AND '...' = C``: the second literal is C's
            return text + m.string[m.end(3) + 1 : m.end()]
        return text + f"{m[4]}'{iso(column, m[5], m.start())}'"

    def before(m: re.Match[str]) -> str:
        return f"'{iso(m[3], m[1], m.start())}'{m[2]}{m[3]}"

    sql = _LITERAL_AFTER.sub(after, sql)
    # a rewritten literal may change length: spans of the new text
    defined = _defined_names(sql)
    return _LITERAL_BEFORE.sub(before, sql)


def _is_negative_indicator(raw: Any) -> bool:
    try:
        return int(str(raw).strip()) < 0
    except ValueError:
        return False


def _whole_digits(value: Any) -> int:
    try:
        number = abs(Decimal(str(value).strip()))
    except ArithmeticError:
        return 0
    if not number.is_finite():
        return sys.maxsize  # infinity or NaN fits no host variable
    return len(str(int(number))) if number >= 1 else 0


def _number_text(value: Any) -> bool:
    """Whether *value* is a number, or text that reads as one."""
    if not isinstance(value, str):
        return True
    try:
        Decimal(value.strip())
    except ArithmeticError:
        return False
    return bool(value.strip())


def _fit(
    var: str, ind: str | None, val: Any, shape: Shape | None, out: _Sink
) -> SqlExecResult | None:
    """Db2's assignment to a host variable of *shape*: a number with more
    whole digits than it holds is SQLCODE -304 (nothing assigned); a string
    longer than it is cut, its indicator set to the full length and SQLWARN1
    to 'W'. None when it fits."""
    if shape is None:
        return None
    if shape[0] == "N" and not isinstance(val, bytes):
        # a DECIMAL(x, p, s) item comes as text ("1234.00"): still a number
        if _number_text(val) and _whole_digits(val) > shape[1]:
            return SqlExecResult(
                sqlcode=SQLCODE_OUT_OF_RANGE,
                message=f"{_format_cell(val)} does not fit host variable {var}",
            )
    elif shape[0] == "X" and isinstance(val, str) and len(val) > shape[1]:
        if ind is not None:
            out.indicators[ind] = len(val)
        return SqlExecResult(sqlcode=SQLCODE_OK, sqlwarn1="W")
    return None


def _unpack_row(
    row: Sequence[Any],
    out_vars: Sequence[tuple[str, str | None]],
    shapes: Mapping[str, Shape] | None = None,
) -> SqlExecResult:
    """One row into its host variables, as Db2 hands a null over: the
    indicator goes to -1 and the host variable is left as it was (no value
    is sent for it), and a null with no indicator to carry it is SQLCODE
    -305 with nothing assigned. With the host variables' *shapes*, a value
    too big for one is -304 and a string cut short warns (`_fit`)."""
    outputs: dict[str, str] = {}
    indicators: dict[str, int] = {}
    shapes = shapes or {}
    warned = ""
    for idx, (var, ind) in enumerate(out_vars):
        val = row[idx] if idx < len(row) else None
        if val is None:
            if ind is None:
                return SqlExecResult(
                    sqlcode=SQLCODE_NULL_WITHOUT_INDICATOR,
                    message=f"null value for {var}, which has no indicator",
                )
            indicators[ind] = -1
            continue
        if ind is not None:
            indicators[ind] = 0
        fit = _fit(var, ind, val, _host_shape(shapes, var), _Sink(indicators))
        if fit is not None and fit.sqlcode != SQLCODE_OK:
            return fit
        if fit is not None:
            warned = fit.sqlwarn1
        outputs[var] = _format_cell(val)
    return SqlExecResult(
        sqlcode=SQLCODE_OK,
        sqlerrd3=1,
        outputs=outputs,
        indicators=indicators,
        sqlwarn1=warned,
    )


@dataclass
class _Sink:
    """Where `_fit` sets an indicator."""

    indicators: dict[str, int]


_SAVEPOINT_NAME_RE = re.compile(r"^[A-Za-z_][A-Za-z0-9_]*$")
_MAX_DIFF_ROWS = 5


def _validate_savepoint_name(name: str) -> str:
    if not _SAVEPOINT_NAME_RE.match(name):
        raise ValueError(f"invalid savepoint name {name!r}")
    return name


def _json_safe_cell(value: Any) -> Any:
    """Convert one SQLite cell value into a deterministic JSON-safe value."""
    if value is None or isinstance(value, (bool, int, str)):
        return value
    if isinstance(value, float):
        return value if math.isfinite(value) else str(value)
    if isinstance(value, (bytes, bytearray, memoryview)):
        return bytes(value).hex()
    return str(value)


def _cell_sort_key(value: Any) -> tuple[int, Any]:
    """Total order across heterogeneous JSON-safe SQLite cell values."""
    if value is None:
        return (0, "")
    if isinstance(value, bool):
        return (1, int(value))
    if isinstance(value, (int, float)):
        return (2, Decimal(str(value)))
    if isinstance(value, str):
        return (3, value)
    return (4, str(value))


def _row_sort_key(
    row: Mapping[str, Any], primary_key: Sequence[str]
) -> tuple[tuple[int, Any], ...]:
    """Deterministic sort key: primary key columns first, then all columns."""
    pk_part = tuple(_cell_sort_key(row.get(col)) for col in primary_key)
    all_part = tuple(_cell_sort_key(row[col]) for col in sorted(row))
    return pk_part + all_part


def _normalize_snapshot_rows(
    rows: Sequence[Mapping[str, Any]],
) -> list[dict[str, Any]]:
    return [{str(k): _json_safe_cell(v) for k, v in row.items()} for row in rows]


def _format_row_diff(
    index: int, actual_row: Mapping[str, Any], expected_row: Mapping[str, Any]
) -> str:
    cols = list(dict.fromkeys([*expected_row.keys(), *actual_row.keys()]))
    changes = [
        f"{col} expected {expected_row.get(col)!r}, got {actual_row.get(col)!r}"
        for col in cols
        if expected_row.get(col) != actual_row.get(col)
        or (col in expected_row) != (col in actual_row)
    ]
    summary = ", ".join(changes[:4])
    if len(changes) > 4:
        summary += f" (+{len(changes) - 4} more cols)"
    return f"row {index}: {summary}"


def _diff_row_entries(
    actual_rows: Sequence[Mapping[str, Any]],
    expected_rows: Sequence[Mapping[str, Any]],
) -> list[str]:
    parts: list[str] = []
    common = min(len(actual_rows), len(expected_rows))
    for idx in range(common):
        if actual_rows[idx] != expected_rows[idx]:
            parts.append(
                _format_row_diff(idx + 1, actual_rows[idx], expected_rows[idx])
            )
            if len(parts) >= _MAX_DIFF_ROWS:
                return parts
    if len(actual_rows) > common:
        parts.append(
            f"extra row {common + 1}: {json.dumps(actual_rows[common], sort_keys=True)}"
        )
    elif len(expected_rows) > common:
        parts.append(
            f"missing row {common + 1}: "
            f"{json.dumps(expected_rows[common], sort_keys=True)}"
        )
    return parts


def diff_table_snapshots(
    actual: Sequence[Mapping[str, Any]],
    expected: Sequence[Mapping[str, Any]],
    *,
    table: str = "",
) -> str | None:
    """Compare two deterministic table snapshots.

    Returns ``None`` when identical, else a concise human-readable diff
    describing row count differences and the first differing/added/removed rows.
    """
    actual_rows = _normalize_snapshot_rows(actual)
    expected_rows = _normalize_snapshot_rows(expected)
    if actual_rows == expected_rows:
        return None
    parts: list[str] = []
    if len(actual_rows) != len(expected_rows):
        parts.append(
            f"expected {len(expected_rows)} row(s), got {len(actual_rows)} row(s)"
        )
    parts.extend(_diff_row_entries(actual_rows, expected_rows))
    prefix = f"table {table}: " if table else ""
    return prefix + "; ".join(parts)


class Db2SqliteEngine:
    """SQLite-backed DB2 execution engine for a test case or persistent batch job."""

    def __init__(
        self,
        db_path: str | Path | None = ":memory:",
        *,
        current_date: str | None = None,
    ) -> None:
        resolved: str | Path = ":memory:" if db_path is None else db_path
        resolved_str = str(resolved)
        if resolved_str != ":memory:" and not resolved_str.startswith("file:"):
            Path(resolved).parent.mkdir(parents=True, exist_ok=True)
        self.db_path: str | Path = resolved
        self._conn = sqlite3.connect(resolved_str, isolation_level=None)
        self._closed = False
        self._exec("PRAGMA foreign_keys = ON")
        self._conn.create_collation("EBCDIC", _ebcdic_collation)
        # Db2's LIKE matches case as written; SQLite's own ignores ASCII case
        self._conn.create_function("like", 2, _db2_like, deterministic=True)
        self._conn.create_function("like", 3, _db2_like, deterministic=True)
        _register_db2_functions(self._conn, current_date)
        self._conn.create_function("__LU_DIGITS", 2, self._digits)
        self.schema_map: dict[str, str] = {}
        #: Canonical DB2 table name (uppercase) -> SQLite table name.
        self._tables: dict[str, str] = {}
        #: SQLite table name (uppercase) -> canonical DB2 table name.
        self._sqlite_to_table: dict[str, str] = {}
        #: SQLite table name (uppercase) -> primary key columns (uppercase).
        self._primary_keys: dict[str, tuple[str, ...]] = {}
        #: System tables created by the emulator (excluded from user snapshots).
        self._system_tables: set[str] = set()
        #: Fixed-point and integer columns -> (whole digits, decimals).
        self._column_shapes: dict[str, tuple[int, int]] = {}
        #: Column names two tables declare with different shapes: DIGITS
        #: of the bare name takes neither.
        self._ambiguous_columns: set[str] = set()
        #: column name -> ``date`` / ``time`` / ``timestamp`` when every
        #: table's column of that name has that type (None: they differ)
        self._datetime_kinds: dict[str, str | None] = {}
        #: column name -> SMALLINT / INTEGER in every table that has one
        self._column_types: dict[str, bool] = {}
        self._int32_cache: frozenset[str] | None = None
        #: Table (SQLite name) -> column -> whether it is SMALLINT / INTEGER /
        #: BIGINT (Db2's AVG of one is an integer).
        self._integer_columns: dict[str, dict[str, bool]] = {}
        #: Table (SQLite name) -> column -> whether it is DECIMAL / NUMERIC
        #: (so ``DECIMAL(p, 0) / n`` performs decimal division via ``__LU_DDIV``).
        self._decimal_columns: dict[str, dict[str, bool]] = {}
        #: Table (SQLite name) -> column -> whether it is DATE / TIME / TIMESTAMP
        #: (for distinguishing duration arithmetic from bare SELECT aliases).
        self._datetime_columns: dict[str, dict[str, bool]] = {}
        #: The host variables' shapes the statement running now was sent.
        self._shapes: dict[str, Shape] = {}
        self._in_txn = False
        self._declared_cursors: dict[str, _DeclaredCursor] = {}
        self._open_cursors: dict[str, _OpenCursor] = {}
        self._tracking_active = False
        self.tables_read: set[str] = set()
        self.tables_written: set[str] = set()
        self._conn.set_authorizer(self._authorizer)

    def _authorizer(
        self,
        action: int,
        arg1: str | None,
        _arg2: str | None,
        _db_name: str | None,
        trigger_name: str | None,
    ) -> int:
        if not self._tracking_active or trigger_name is not None or not arg1:
            return sqlite3.SQLITE_OK
        key = arg1.upper()
        if key.startswith("SQLITE_") or key in self._system_tables:
            return sqlite3.SQLITE_OK
        canonical = self._sqlite_to_table.get(key, key)
        if action == sqlite3.SQLITE_READ:
            self.tables_read.add(canonical)
        elif action in (
            sqlite3.SQLITE_INSERT,
            sqlite3.SQLITE_UPDATE,
            sqlite3.SQLITE_DELETE,
        ):
            self.tables_written.add(canonical)
        return sqlite3.SQLITE_OK

    def _exec(self, sql: str, params: Sequence[Any] | None = None) -> sqlite3.Cursor:
        """Clear thread-local UDF error flags and execute one SQLite statement."""
        _clear_udf_errors()
        if params is None:
            return self._conn.execute(sql)
        return self._conn.execute(sql, params)

    @property
    def in_transaction(self) -> bool:
        """True while an explicit SQLite transaction is open."""
        return not self._closed and (self._in_txn or self._conn.in_transaction)

    @property
    def is_closed(self) -> bool:
        """True after :meth:`close` has closed the underlying connection."""
        return self._closed

    def close(self) -> None:
        if not self._closed:
            self._closed = True
            self._conn.close()

    def __enter__(self) -> Self:
        return self

    def __exit__(
        self,
        exc_type: type[BaseException] | None,
        exc_val: BaseException | None,
        exc_tb: TracebackType | None,
    ) -> None:
        self.close()

    def _digits(self, value: Any, name: Any) -> str | None:
        """DIGITS of a host variable or column: as many digits as it holds
        (its precision), leading zeros included."""
        text = str(name).upper()
        if text.startswith(":"):  # a host variable: its own picture
            shape = _host_shape(self._shapes, text[1:])
            if shape is not None and shape[0] == "N":
                return digits(value, shape[1] + shape[2], shape[2])
        else:
            # TABLE.COL first; a bare name only when every table's column
            # of that name has one shape (an alias is not resolved)
            column = self._column_shapes.get(text) or self._column_shapes.get(
                text.rpartition(".")[2]
            )
            if column is not None:
                whole, scale = column
                return digits(value, whole + scale, scale)
        if value is None:
            return None
        return digits_text(value)

    def _dummy_table(self) -> None:
        """SYSIBM.SYSDUMMY1, the one-row table Db2 always has, unless the
        DDL defines it."""
        if "SYSIBM.SYSDUMMY1" in self.schema_map:
            return
        name = _table_sqlite_name("SYSIBM.SYSDUMMY1", set(self.schema_map.values()))
        self._exec(f'CREATE TABLE IF NOT EXISTS "{name}" ("IBMREQD" TEXT)')
        if not self._exec(f'SELECT 1 FROM "{name}"').fetchone():
            self._exec(f"INSERT INTO \"{name}\" VALUES ('Y')")
        self.schema_map["SYSIBM.SYSDUMMY1"] = name
        self.schema_map.setdefault("SYSDUMMY1", name)
        key = name.upper()
        self._system_tables.add(key)
        self._decimal_columns.setdefault(key, {"IBMREQD": False})
        self._datetime_columns.setdefault(key, {"IBMREQD": False})

    def _ensure_txn(self) -> None:
        if not self._conn.in_transaction:
            self._exec("BEGIN")
        self._in_txn = True

    def commit(self) -> None:
        """Commit any open transaction (keeping ``WITH HOLD`` cursors)."""
        self._do_commit()

    def rollback(self) -> None:
        """Roll back any open transaction and close all open cursors."""
        self._do_rollback()

    def savepoint(self, name: str) -> None:
        """Create a named SQLite savepoint inside the active transaction."""
        safe = _validate_savepoint_name(name)
        self._ensure_txn()
        self._exec(f'SAVEPOINT "{safe}"')

    def release_savepoint(self, name: str) -> None:
        """Release a named savepoint without committing the outer transaction."""
        safe = _validate_savepoint_name(name)
        self._exec(f'RELEASE SAVEPOINT "{safe}"')

    def rollback_to_savepoint(self, name: str) -> None:
        """Roll back to a named savepoint and clear open cursors."""
        safe = _validate_savepoint_name(name)
        self._exec(f'ROLLBACK TO SAVEPOINT "{safe}"')
        self._open_cursors.clear()

    def reset_step_tracking(self) -> None:
        """Clear per-step ``tables_read`` and ``tables_written`` sets."""
        self.tables_read.clear()
        self.tables_written.clear()

    def begin_step(self) -> None:
        """Start a batch step: clear step tracking/cursors and open a transaction."""
        self.reset_step_tracking()
        self._open_cursors.clear()
        self._ensure_txn()

    def commit_step(self) -> None:
        """Finish a successful batch step: commit uncommitted work and close cursors."""
        self._do_commit()
        self._open_cursors.clear()

    def rollback_step(self) -> None:
        """Abort a failed/abended batch step: roll back uncommitted work and close cursors."""
        self._do_rollback()
        self._open_cursors.clear()

    def clear_cursors(self) -> None:
        """Clear all declared and open cursors (between batch programs)."""
        self._open_cursors.clear()
        self._declared_cursors.clear()

    def register_cursors(
        self, cursors: Mapping[str, str], *, replace: bool = True
    ) -> None:
        """Register a program's ``DECLARE CURSOR`` statements on this engine."""
        if replace:
            self.clear_cursors()
        for declaration in cursors.values():
            self.execute_sql(declaration)

    def _record_table_metadata(self, table: DdlTable) -> None:
        sqlite_name = self.schema_map[table.name.upper()].upper()
        if table.primary_key:
            self._primary_keys[sqlite_name] = tuple(
                col.upper() for col in table.primary_key
            )
        int_kinds = self._integer_columns.setdefault(sqlite_name, {})
        dec_kinds = self._decimal_columns.setdefault(sqlite_name, {})
        dt_kinds = self._datetime_columns.setdefault(sqlite_name, {})
        for col in table.columns:
            base = col.data_type.upper().split("(", 1)[0].strip()
            bare = col.name.upper()
            int_kinds[bare] = base in _INTEGER_RANGE
            dec_kinds[bare] = _decimal_shape(col.data_type) is not None
            dt_kinds[bare] = base in _DATETIME_CHECKS
            self._note_datetime(col)
            shape = _column_shape(col.data_type)
            if shape is None:
                continue
            self._column_shapes[f"{table.name.upper()}.{bare}"] = shape
            if self._column_shapes.get(bare, shape) != shape:
                self._ambiguous_columns.add(bare)
            if bare in self._ambiguous_columns:
                self._column_shapes.pop(bare, None)
            else:
                self._column_shapes[bare] = shape

    def _register_ddl_table_name(self, table: DdlTable, existing: set[str]) -> str:
        canonical = table.name.upper()
        if canonical in self.schema_map:
            sqlite_name = self.schema_map[canonical]
        else:
            sqlite_name = _table_sqlite_name(table.name, existing)
            existing.add(sqlite_name)
            self.schema_map[canonical] = sqlite_name
            short = canonical.rpartition(".")[2]
            self.schema_map.setdefault(short, sqlite_name)
        self._tables[canonical] = sqlite_name
        self._sqlite_to_table[sqlite_name.upper()] = canonical
        return sqlite_name

    def load_ddl(
        self, ddl_source: str | Path, *, if_not_exists: bool = False
    ) -> list[str]:
        """Parse DB2 DDL text or file with ``lucille.defs.api.parse_ddl`` and
        create all tables and indexes in SQLite. Returns created table names.

        When *if_not_exists* is True (or reopening an existing persistent
        SQLite database), existing tables and rows are preserved while DB2
        schema/column metadata is re-registered in memory."""
        _ = if_not_exists  # SQL DDL always uses IF NOT EXISTS; mapping is idempotent.
        text = (
            ddl_source.read_text(encoding="utf-8", errors="replace")
            if isinstance(ddl_source, Path)
            else ddl_source
        )
        parsed = parse_ddl(text)
        existing = set(self.schema_map.values())
        created: list[str] = []
        for table in parsed.tables:
            self._register_ddl_table_name(table, existing)
        for table in parsed.tables:
            sqlite_name = self.schema_map[table.name.upper()]
            # Built first: a table the triggers refuse is not created.
            triggers = _table_triggers(table, sqlite_name)
            self._exec(_build_create_table_sql(table, sqlite_name, self.schema_map))
            for trigger in triggers:
                self._exec(trigger)
            created.append(sqlite_name)
        self._create_indexes(parsed.indexes)
        for table in parsed.tables:
            self._record_table_metadata(table)
        self._dummy_table()
        return created

    def _create_indexes(self, indexes: Sequence[Mapping[str, Any]]) -> None:
        for idx in indexes:
            idx_name = str(idx.get("name") or "").upper().replace(".", "__")
            tbl_raw = str(idx.get("table") or "").upper()
            tbl = self.schema_map.get(tbl_raw, tbl_raw.rpartition(".")[2] or tbl_raw)
            cols = idx.get("columns") or ()
            if not idx_name or not tbl or not cols:
                continue
            unique = "UNIQUE " if idx.get("unique") else ""
            col_sql = ", ".join(f'"{str(c).upper()}"' for c in cols)
            self._exec(
                f'CREATE {unique}INDEX IF NOT EXISTS "{idx_name}" ON "{tbl}" ({col_sql})'
            )

    def _resolve_table(self, table: str) -> str:
        upper = table.upper()
        return self.schema_map.get(upper, upper.rpartition(".")[2] or upper)

    def _insert_seed_rows(
        self, table: str, target: str, rows: Sequence[Mapping[str, Any]]
    ) -> int:
        count = 0
        for row in rows:
            if not isinstance(row, Mapping):
                raise SeedError(
                    f"seed row {count + 1} of table {table.upper()} is no object "
                    f"of column values (a {type(row).__name__})"
                )
            cols = [str(k).upper() for k in row]
            col_sql = ", ".join(f'"{c}"' for c in cols)
            placeholders = ", ".join("?" for _ in cols)
            try:
                self._exec(
                    f'INSERT INTO "{target}" ({col_sql}) VALUES ({placeholders})',
                    list(row.values()),
                )
            except (sqlite3.Error, OverflowError) as exc:
                code = (
                    _map_sqlite_error(exc, "INSERT", bound=True)
                    if isinstance(exc, sqlite3.Error)
                    else SQLCODE_NUMERIC_RANGE
                )
                raise SeedError(
                    f"seed row {count + 1} of table {table.upper()} is refused "
                    f"(SQLCODE {code}): {exc}"
                ) from exc
            count += 1
        return count

    def seed_rows(self, table: str, rows: Sequence[Mapping[str, Any]]) -> int:
        """Insert seed rows into *table* (committed immediately)."""
        shape: object = rows  # read from JSON: any shape may come
        if not isinstance(shape, (list, tuple)):
            raise SeedError(f"the seed of table {table.upper()} is no list of rows")
        if not rows:
            return 0
        target = self._resolve_table(table)
        if self._conn.in_transaction:
            self._exec("SAVEPOINT __lu_seed")
            released = False
            try:
                count = self._insert_seed_rows(table, target, rows)
                self._exec("RELEASE SAVEPOINT __lu_seed")
                released = True
            finally:
                if not released:
                    self._exec("ROLLBACK TO SAVEPOINT __lu_seed")
                    self._exec("RELEASE SAVEPOINT __lu_seed")
            self._exec("COMMIT")
            self._in_txn = False
            return count
        self._exec("BEGIN")
        committed = False
        try:
            count = self._insert_seed_rows(table, target, rows)
            self._exec("COMMIT")
            committed = True
            return count
        finally:
            if not committed:
                self._exec("ROLLBACK")

    def seed_csv(self, table: str, csv_path: Path) -> int:
        """Seed *table* from a CSV file whose header row names the columns."""
        with csv_path.open("r", encoding="utf-8-sig", newline="") as handle:
            reader = csv.DictReader(handle)
            rows = [
                {k: (None if v == "" else v) for k, v in row.items() if k is not None}
                for row in reader
            ]
        return self.seed_rows(table, rows)

    def seed_json(self, json_path: Path) -> dict[str, int]:
        """Seed one or more tables from a JSON mapping ``{table: [row_dicts]}``."""
        payload = json.loads(json_path.read_text(encoding="utf-8"))
        if not isinstance(payload, Mapping):
            raise ValueError("seed JSON must map table names to lists of row objects")
        counts: dict[str, int] = {}
        for table, rows in payload.items():
            # the value as it is: seed_rows refuses null or an object
            counts[str(table).upper()] = self.seed_rows(str(table), rows)
        return counts

    def table_names(self) -> list[str]:
        """Return sorted user table names (excluding SQLite internals and
        synthesized ``SYSIBM.SYSDUMMY1``)."""
        names = set(self._tables.keys())
        rows = self._exec(
            "SELECT name FROM sqlite_master "
            "WHERE type = 'table' AND name NOT LIKE 'sqlite_%'"
        ).fetchall()
        user_has_dummy = (
            "SYSIBM.SYSDUMMY1" in self._tables or "SYSDUMMY1" in self._tables
        )
        for (raw_name,) in rows:
            key = str(raw_name).upper()
            if key in self._system_tables or (
                key == "SYSDUMMY1" and not user_has_dummy
            ):
                continue
            names.add(self._sqlite_to_table.get(key, key))
        return sorted(names)

    def _table_pk_columns(self, sqlite_name: str) -> tuple[str, ...]:
        key = sqlite_name.upper()
        cached = self._primary_keys.get(key)
        if cached is not None:
            return cached
        info = self._exec(f'PRAGMA table_info("{sqlite_name}")').fetchall()
        pk_cols = sorted(
            ((int(row[5]), str(row[1]).upper()) for row in info if int(row[5]) > 0),
            key=lambda item: item[0],
        )
        result = tuple(col for _, col in pk_cols)
        self._primary_keys[key] = result
        return result

    def dump_table(self, table: str) -> list[dict[str, Any]]:
        """Return all current rows of *table* as dicts keyed by uppercase column."""
        target = self._resolve_table(table)
        cur = self._exec(f'SELECT * FROM "{target}"')
        cols = [desc[0].upper() for desc in (cur.description or ())]
        return [dict(zip(cols, row, strict=True)) for row in cur.fetchall()]

    def snapshot_tables(
        self, tables: Sequence[str] | None = None
    ) -> dict[str, list[dict[str, Any]]]:
        """Export deterministic, JSON-safe row snapshots for *tables* (or all
        user tables when ``None``), sorted by primary key then all columns."""
        targets = (
            self.table_names()
            if tables is None
            else [str(name).upper() for name in tables]
        )
        snapshot: dict[str, list[dict[str, Any]]] = {}
        for name in targets:
            sqlite_name = self._resolve_table(name)
            pk_cols = self._table_pk_columns(sqlite_name)
            rows = _normalize_snapshot_rows(self.dump_table(name))
            rows.sort(key=lambda row: _row_sort_key(row, pk_cols))
            snapshot[name] = rows
        return snapshot

    def dump_tables(
        self, tables: Sequence[str] | None = None
    ) -> dict[str, list[dict[str, Any]]]:
        """Alias for :meth:`snapshot_tables`."""
        return self.snapshot_tables(tables)

    def _int32_columns(self) -> frozenset[str]:
        """The column names that are SMALLINT or INTEGER in every table."""
        if self._int32_cache is None:
            self._int32_cache = frozenset(
                name for name, kind in self._column_types.items() if kind
            )
        return self._int32_cache

    def _note_datetime(self, col: DdlColumn) -> None:
        base = col.data_type.upper().split("(", 1)[0].strip()
        name = col.name.upper()
        small = base in ("SMALLINT", "INTEGER", "INT")
        if name in self._column_types and self._column_types[name] != small:
            self._column_types[name] = False
        else:
            self._column_types[name] = small
        self._int32_cache = None
        self._note_datetime_kind(col)

    def _note_datetime_kind(self, col: DdlColumn) -> None:
        base = col.data_type.upper().split("(", 1)[0].strip()
        kind = base.lower() if base in _DATETIME_CHECKS else None
        name = col.name.upper()
        if name in self._datetime_kinds and self._datetime_kinds[name] != kind:
            self._datetime_kinds[name] = None
        else:
            self._datetime_kinds[name] = kind

    def _bind(
        self, sql: str, in_vars: Sequence[tuple[str, str | None]], host_vars: Any
    ) -> list[Any]:
        """The parameters of *sql*, a USA / EUR / JIS date or time bound to a
        datetime column brought to ISO as Db2 converts it (stored and
        compared as text, ``06/15/2025`` would miss every ISO range)."""
        params = _bind_params(in_vars, host_vars)
        if not any(self._datetime_kinds.values()):
            return params
        kinds = _param_columns(sql)
        for i, column in enumerate(kinds[: len(params)]):
            kind = self._datetime_kinds.get(column or "")
            if kind:
                params[i] = to_iso(kind, params[i])
        return params

    def _postprocess_sql(self, sql: str, kind: str) -> str:
        sql = mark_integer_arithmetic(sql, self._int32_columns())
        if kind in ("SELECT_INTO", "DECLARE"):
            sql = text_decimal_items(sql)
        if any(self._datetime_kinds.values()) and "'" in sql:
            sql = _iso_literals(sql, self._datetime_kinds)
        if self._integer_columns and _AVG_RE.search(sql):
            sql = _integer_averages(sql, self._integer_columns)
        return sql

    def execute_sql(
        self,
        sql_text: str,
        host_vars: Mapping[str, Any] | None = None,
        shapes: Mapping[str, Shape] | None = None,
    ) -> SqlExecResult:
        """Execute one DB2 ``EXEC SQL`` statement and return a
        :class:`SqlExecResult`. *shapes* (host variable -> `Shape`) lets the
        answer check what each output fits (-304, SQLWARN1)."""
        vars_map = host_vars or {}
        self._shapes = {k.upper(): v for k, v in (shapes or {}).items()}
        if not self.schema_map:
            self._dummy_table()
        issue = validate_db2_sql(sql_text)
        if issue is not None:
            return SqlExecResult(sqlcode=SQLCODE_UNTRANSLATABLE, message=issue.reason)
        cleaned = _strip_sql_comments(sql_text)
        if any(pat.match(cleaned) for pat in _DECLARATIVE_PATTERNS):
            return SqlExecResult(sqlcode=SQLCODE_OK)
        translated = translate_db2_sql(
            cleaned,
            self.schema_map,
            decimal_columns=self._decimal_columns,
            datetime_columns=self._datetime_columns,
            host_vars=vars_map,
        )
        post = self._postprocess_sql(translated.sql, translated.kind)
        if post != translated.sql:
            translated = dataclasses.replace(translated, sql=post)
        self._tracking_active = True
        try:
            return self._dispatch(translated, vars_map, raw_sql=cleaned)
        finally:
            self._tracking_active = False

    def _dispatch(
        self,
        translated: TranslatedSql,
        host_vars: Mapping[str, Any],
        *,
        raw_sql: str = "",
    ) -> SqlExecResult:
        kind = translated.kind
        if kind == "COMMIT":
            return self._do_commit()
        if kind == "ROLLBACK":
            return self._do_rollback()
        if kind == "DECLARE":
            self.declare(translated, raw_sql=raw_sql)
            return SqlExecResult(sqlcode=SQLCODE_OK)
        if kind == "OPEN":
            return self._do_open(translated.cursor_name or "", host_vars)
        if kind == "FETCH":
            return self._do_fetch(translated.cursor_name or "", translated.out_vars)
        if kind == "CLOSE":
            return self._do_close(translated.cursor_name or "")
        if kind == "SELECT_INTO":
            return self._do_select_into(translated, host_vars)
        return self._do_dml(translated, host_vars)

    def declare(self, translated: TranslatedSql, raw_sql: str = "") -> None:
        """Register a cursor from its translated DECLARE."""
        assert translated.cursor_name is not None
        self._declared_cursors[translated.cursor_name] = _DeclaredCursor(
            name=translated.cursor_name,
            sql=translated.sql,
            in_vars=translated.in_vars,
            with_hold=translated.with_hold,
            raw_sql=raw_sql,
        )

    def _resolve_cursor_sql(
        self, declared: _DeclaredCursor, host_vars: Mapping[str, Any]
    ) -> str:
        """Re-translate a parameterised cursor with live OPEN *host_vars* so
        duration disambiguation sees bound runtime values."""
        if not (declared.in_vars and declared.raw_sql):
            return declared.sql
        retranslated = translate_db2_sql(
            declared.raw_sql,
            self.schema_map,
            decimal_columns=self._decimal_columns,
            datetime_columns=self._datetime_columns,
            host_vars=host_vars,
        )
        return self._postprocess_sql(retranslated.sql, retranslated.kind)

    def _do_commit(self) -> SqlExecResult:
        if self._conn.in_transaction:
            self._exec("COMMIT")
        self._in_txn = False
        self._open_cursors = {
            name: cur for name, cur in self._open_cursors.items() if cur.with_hold
        }
        return SqlExecResult(sqlcode=SQLCODE_OK)

    def _do_rollback(self) -> SqlExecResult:
        if self._conn.in_transaction:
            self._exec("ROLLBACK")
        self._in_txn = False
        self._open_cursors.clear()
        return SqlExecResult(sqlcode=SQLCODE_OK)

    def _do_open(self, cursor_name: str, host_vars: Mapping[str, Any]) -> SqlExecResult:
        declared = self._declared_cursors.get(cursor_name)
        if declared is None:
            return SqlExecResult(
                sqlcode=SQLCODE_CURSOR_NOT_DECLARED,
                message=f"cursor {cursor_name} is not declared",
            )
        if cursor_name in self._open_cursors:
            return SqlExecResult(
                sqlcode=SQLCODE_CURSOR_ALREADY_OPEN,
                message=f"cursor {cursor_name} is already open",
            )
        sql = self._resolve_cursor_sql(declared, host_vars)
        params = self._bind(sql, declared.in_vars, host_vars)
        try:
            cur = self._exec(sql, params)
            rows = cur.fetchall()
        except OverflowError as exc:
            return SqlExecResult(sqlcode=SQLCODE_NUMERIC_RANGE, message=str(exc))
        except sqlite3.Error as exc:
            return SqlExecResult(
                sqlcode=_map_sqlite_error(exc, "SELECT"), message=str(exc)
            )
        self._open_cursors[cursor_name] = _OpenCursor(
            name=cursor_name, rows=rows, position=0, with_hold=declared.with_hold
        )
        return SqlExecResult(sqlcode=SQLCODE_OK)

    def _do_fetch(
        self, cursor_name: str, out_vars: Sequence[tuple[str, str | None]]
    ) -> SqlExecResult:
        open_cur = self._open_cursors.get(cursor_name)
        if open_cur is None:
            return SqlExecResult(
                sqlcode=SQLCODE_CURSOR_NOT_OPEN,
                message=f"cursor {cursor_name} is not open",
            )
        if open_cur.position >= len(open_cur.rows):
            return SqlExecResult(sqlcode=SQLCODE_NOT_FOUND)
        row = open_cur.rows[open_cur.position]
        open_cur.position += 1
        return _unpack_row(row, out_vars, self._shapes)

    def _do_close(self, cursor_name: str) -> SqlExecResult:
        if cursor_name not in self._open_cursors:
            return SqlExecResult(
                sqlcode=SQLCODE_CURSOR_NOT_OPEN,
                message=f"cursor {cursor_name} is not open",
            )
        del self._open_cursors[cursor_name]
        return SqlExecResult(sqlcode=SQLCODE_OK)

    def _do_select_into(
        self, translated: TranslatedSql, host_vars: Mapping[str, Any]
    ) -> SqlExecResult:
        params = self._bind(translated.sql, translated.in_vars, host_vars)
        try:
            cur = self._exec(translated.sql, params)
            # Two rows tell "one" from "more than one"; the rest stay unread.
            rows = cur.fetchmany(2)
        except OverflowError as exc:
            return SqlExecResult(sqlcode=SQLCODE_NUMERIC_RANGE, message=str(exc))
        except sqlite3.Error as exc:
            return SqlExecResult(
                sqlcode=_map_sqlite_error(exc, "SELECT"), message=str(exc)
            )
        if not rows:
            return SqlExecResult(sqlcode=SQLCODE_NOT_FOUND)
        if len(rows) > 1:
            return SqlExecResult(
                sqlcode=SQLCODE_CARDINALITY,
                message="SELECT INTO returned more than one row",
            )
        return _unpack_row(rows[0], translated.out_vars, self._shapes)

    def _do_dml(
        self, translated: TranslatedSql, host_vars: Mapping[str, Any]
    ) -> SqlExecResult:
        self._ensure_txn()
        params = self._bind(translated.sql, translated.in_vars, host_vars)
        try:
            cur = self._exec(translated.sql, params)
        except OverflowError as exc:
            return SqlExecResult(sqlcode=SQLCODE_NUMERIC_RANGE, message=str(exc))
        except sqlite3.Error as exc:
            bound = bool(translated.in_vars)
            return SqlExecResult(
                sqlcode=_map_sqlite_error(exc, translated.kind, bound),
                message=str(exc),
                sqlstate=_limit_sqlstate(str(exc)),
            )
        if cur.rowcount >= 0:
            affected = cur.rowcount
        elif translated.kind in ("UPDATE", "DELETE", "INSERT"):
            row = self._exec("SELECT changes()").fetchone()
            affected = int(row[0]) if row else 0
        else:
            affected = 0
        # An INSERT ... SELECT that inserts nothing is "not found" too.
        if translated.kind in ("UPDATE", "DELETE", "INSERT") and affected == 0:
            return SqlExecResult(sqlcode=SQLCODE_NOT_FOUND, sqlerrd3=0)
        return SqlExecResult(sqlcode=SQLCODE_OK, sqlerrd3=affected)


#: The request field naming the host variables' shapes (`parse_shapes`).
SHAPES_FIELD = "__SHAPES"

#: The mark `splicer.broker_splice` puts on a numeric field's name.
_NUMERIC_MARK = "#N"


def _host_value(name: str, value: str) -> tuple[str, Any]:
    """A request field as the engine binds it: one marked numeric becomes a
    number (a whole one an exact integer; anything beyond SQLite's 64-bit
    range triggers a structured numeric-range error on bind instead of
    silently rounding to float)."""
    if not name.endswith(_NUMERIC_MARK):
        return name, value
    name = name[: -len(_NUMERIC_MARK)]
    text = value.strip()
    whole, _, fraction = text.partition(".")
    try:
        if not fraction.strip("0"):
            return name, 0 if whole in ("", "+", "-") else int(whole)
        return name, float(text)
    except ValueError:
        return name, value


class Db2SqliteBrokerHandler:
    """Phase 2 broker handler dispatching ``category="SQL"`` to
    :class:`Db2SqliteEngine`."""

    def __init__(self, engine: Db2SqliteEngine) -> None:
        self.engine = engine

    def handle(self, request: BrokerRequest) -> BrokerResponse:
        sql_text = request.fields.get("SQL") or request.key
        host_vars = dict(
            _host_value(k, v)
            for k, v in request.fields.items()
            if k.upper() != "SQL" and not k.startswith("__")
        )
        shapes = parse_shapes(request.fields.get(SHAPES_FIELD, ""))
        result = self.engine.execute_sql(sql_text, host_vars, shapes)
        fields: dict[str, str] = {
            "SQLCODE": str(result.sqlcode),
            "SQLSTATE": result.sqlstate
            or SQLSTATE_BY_SQLCODE.get(
                result.sqlcode, "00000" if result.sqlcode >= 0 else "58004"
            ),
            "SQLERRD3": str(result.sqlerrd3),
            # Every statement sets the warnings afresh, as Db2 does.
            "SQLWARN0": result.sqlwarn1 or " ",
            "SQLWARN1": result.sqlwarn1 or " ",
        }
        fields.update(result.outputs)
        # A VARCHAR host variable also gets its text's length (the splice
        # names them, `splicer.broker_splice.VARCHAR_FIELD`).
        for name in filter(None, request.fields.get("__VARCHAR", "").split(",")):
            if name in result.outputs:
                fields[f"{name}#L"] = str(len(result.outputs[name]))
        for ind_name, ind_val in result.indicators.items():
            fields[ind_name] = str(ind_val)
        if result.message:
            fields["SQLERRMC"] = result.message[:70]
        return BrokerResponse(
            seq=request.seq,
            status=str(result.sqlcode),
            fields=fields,
        )
