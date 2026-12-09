"""
SQL statement AST nodes for embedded SQL in COBOL programs.

This module provides comprehensive AST nodes for all types of SQL statements
embedded within COBOL EXEC SQL blocks, with structured output for analysis.
"""

import re
from collections.abc import Callable
from dataclasses import dataclass, field
from typing import Any, ClassVar

from .ast_base import SourceLocation
from .statements import CobolStatement

# Pre-compiled regex patterns for SQL statement parsing (avoids re-compilation per statement)
# A host variable may be qualified by its host structure (``:DCLEMP.EMPNO``
# is EMPNO OF DCLEMP); the captured name is the variable itself -- the last
# component -- which is what a DATA DIVISION or DCLGEN lookup needs. Taking
# the first component reported the structure (DCLEMP) and hid the field.
_SQL_HV_QUALIFIERS = r"(?:[A-Za-z][A-Za-z0-9_-]*\.)*"
_SQL_HOST_VAR_RE = re.compile(r":" + _SQL_HV_QUALIFIERS + r"([A-Za-z][A-Za-z0-9_-]*)")
_SQL_INDICATOR_RE = re.compile(
    r":" + _SQL_HV_QUALIFIERS + r"([A-Za-z][A-Za-z0-9_-]*)\s*:\s*"
    r"" + _SQL_HV_QUALIFIERS + r"([A-Za-z][A-Za-z0-9_-]*)"
)
_SQL_INDICATOR_KW_RE = re.compile(
    r"\bINDICATOR\s*:" + _SQL_HV_QUALIFIERS + r"([A-Za-z][A-Za-z0-9_-]*)",
    re.IGNORECASE,
)
# A table name may be qualified (schema.table, location.schema.table); matching
# only the first part used to report the schema itself (BANK) as a table.
_SQL_TABLE_NAME = r"([A-Za-z_#@$][A-Za-z0-9_#@$]*(?:\.[A-Za-z_#@$][A-Za-z0-9_#@$]*)*)"
_SQL_FROM_TABLE_RE = re.compile(r"FROM\s+" + _SQL_TABLE_NAME, re.IGNORECASE)
_SQL_JOIN_TABLE_RE = re.compile(r"JOIN\s+" + _SQL_TABLE_NAME, re.IGNORECASE)
# ``SET :hv = (SELECT ...)`` and ``VALUES (SELECT ...) INTO :hv``: Db2's
# assignment forms, whose scalar fullselect reads its tables (#400).
_SQL_ASSIGNMENT_RE = re.compile(r"\s*(?:SET|VALUES)\b", re.IGNORECASE)
_SQL_INTO_TABLE_RE = re.compile(r"INTO\s+" + _SQL_TABLE_NAME, re.IGNORECASE)
_SQL_UPDATE_TABLE_RE = re.compile(r"UPDATE\s+" + _SQL_TABLE_NAME, re.IGNORECASE)
# ``TRUNCATE [TABLE] name [DROP|REUSE STORAGE] ... [IMMEDIATE]`` (DB2 for z/OS).
_SQL_LOCK_TABLE_RE = re.compile(r"^LOCK\s+TABLE\s+" + _SQL_TABLE_NAME, re.IGNORECASE)
# ``SET :hv = ...`` / ``SET (:a, :b) = ...``: not SET CONNECTION, SET
# CURRENT ... (special registers), which stay UNKNOWN.
_SQL_SET_HOST_RE = re.compile(r"^SET\s+\(?\s*:", re.IGNORECASE)
_SQL_TRUNCATE_TABLE_RE = re.compile(
    r"^TRUNCATE\s+(?:TABLE\s+)?" + _SQL_TABLE_NAME, re.IGNORECASE
)
# A host-variable list (``INTO`` / ``USING``): each item is ``:hv``, optionally
# qualified (``:REC.FIELD``) and optionally followed by its indicator
# (``:hv:ind`` / ``:hv INDICATOR :ind``). The EXEC text collector writes no
# blank before a colon (``INTO:WS-A``), so none is required after the keyword
# -- requiring one (``INTO\s+``) left into_variables empty for every parsed
# program, and an indicator ended the list at its first item.
_SQL_HV = r":[A-Za-z][A-Za-z0-9_-]*(?:\.[A-Za-z][A-Za-z0-9_-]*)*"
_SQL_HV_ITEM = rf"{_SQL_HV}(?:\s*(?:INDICATOR\s*)?{_SQL_HV})?"
_SQL_HV_LIST = rf"({_SQL_HV_ITEM}(?:\s*,\s*{_SQL_HV_ITEM})*)"
_SQL_INTO_VARS_RE = re.compile(r"\bINTO\s*" + _SQL_HV_LIST, re.IGNORECASE)
# ``DECLARE C1 [ASENSITIVE|INSENSITIVE|SENSITIVE {STATIC|DYNAMIC}]
# [NO SCROLL|SCROLL] CURSOR``: the sensitivity / scrollability words stand
# between the name and CURSOR. Accepts bare and Db2 delimited identifiers.
_SQL_DELIMITED_IDENT = r'"(?:[^"]|"")+"'
_SQL_CURSOR_IDENT = rf"(?:{_SQL_DELIMITED_IDENT}|[A-Za-z_][A-Za-z0-9_-]*)"
_SQL_CURSOR_IDENT_RE = re.compile(_SQL_CURSOR_IDENT)
_SQL_TABLE_IDENT = rf"(?:{_SQL_DELIMITED_IDENT}|[A-Za-z_][A-Za-z0-9_]*)"
_SQL_TABLE_NAME_PART_RE = re.compile(rf'({_SQL_DELIMITED_IDENT})|\s*\.\s*|([^"\s.]+)')
_SQL_DECLARE_CURSOR_RE = re.compile(
    rf"DECLARE\s+({_SQL_CURSOR_IDENT})\s+"
    r"(?:(?:ASENSITIVE|INSENSITIVE|SENSITIVE|STATIC|DYNAMIC|NO|SCROLL)\s+)*"
    r"CURSOR\b",
    re.IGNORECASE,
)
# The table may be qualified (``DECLARE SCHEMA.TABLE TABLE`` -- every DCLGEN
# member is) and may use Db2 delimited identifiers (``"MY SCHEMA"."MY TABLE"``);
# the token-joined SQL text may carry spaces around the period
# (``BANK. ACCOUNT``), which is normalized outside quotes.
_SQL_DECLARE_TABLE_RE = re.compile(
    rf"DECLARE\s+({_SQL_TABLE_IDENT}(?:\s*\.\s*{_SQL_TABLE_IDENT})*)\s+TABLE\b",
    re.IGNORECASE,
)
# Matches a single column definition: NAME  TYPE[(len[,scale])]  [NOT NULL]
_SQL_COLUMN_DEF_RE = re.compile(
    r"([A-Za-z_][A-Za-z0-9_]*)"  # column name
    r"\s+((?:CHAR(?:ACTER)?\s+VARYING)|[A-Za-z][A-Za-z0-9]*)"  # DB2 type keyword(s)
    r"(?:\s*\(\s*(\d+)(?:\s*,\s*(\d+))?\s*\))?"  # optional (len) or (prec,scale)
    r"(?:\s+(NOT\s+NULL))?",  # optional NOT NULL
    re.IGNORECASE,
)
_SQL_NOT_NULL_RE = re.compile(r"\bNOT\s+NULL\b", re.IGNORECASE)
_SQL_WITH_HOLD_RE = re.compile(r"\bWITH\s+HOLD\b", re.IGNORECASE)
_SQL_FOR_UPDATE_RE = re.compile(r"\bFOR\s+UPDATE\b", re.IGNORECASE)
_SQL_FETCH_WORD_RE = re.compile(
    rf"{_SQL_DELIMITED_IDENT}"
    r"|:[A-Za-z_][A-Za-z0-9_-]*(?:\.[A-Za-z_][A-Za-z0-9_-]*)*"
    r"|[A-Za-z_][A-Za-z0-9_-]*"
    r"|[+-]?\d+"
)
_SQL_FETCH_ROWS_RE = re.compile(r"\bFOR\s+(\d+)\s+ROWS?\b", re.IGNORECASE)
#: Words that may stand between FETCH and the cursor name (DB2 for z/OS:
#: sensitivity, WITH CONTINUE, FROM, and the scroll / rowset orientations).
_SQL_FETCH_SKIP_WORDS = frozenset(
    {"INSENSITIVE", "SENSITIVE", "WITH", "CONTINUE", "ROWSET", "STARTING", "AT", "FROM"}
)
_SQL_FETCH_ORIENTATIONS = frozenset(
    {"NEXT", "PRIOR", "FIRST", "LAST", "CURRENT", "BEFORE", "AFTER"}
)
#: Orientations followed by a position operand (an integer or a host variable).
_SQL_FETCH_POSITIONED = frozenset({"ABSOLUTE", "RELATIVE"})
_SQL_FETCH_NON_CURSOR_KEYWORDS = frozenset({"INTO", "FOR", "USING"})


def _parse_fetch_clause(sql: str) -> tuple[str | None, str | None, int | None]:
    """Read ``(orientation, cursor name, rowset size)`` off a FETCH statement.

    ``FETCH [SENSITIVE] [WITH CONTINUE] [orientation] [FROM] cursor
    [FOR n ROWS] ...``. The cursor is the first word that is none of the
    words that may precede it; a regex taking "the word after FETCH [NEXT]
    [FROM]" read ``FETCH NEXT ROWSET FROM C1`` as cursor ``ROWSET``,
    ``FETCH ABSOLUTE 5 FROM C1`` as ``ABSOLUTE`` and ``FETCH PRIOR FROM C1``
    as no cursor at all. Delimited identifiers (e.g. ``"NEXT"`` or
    ``"MY CURSOR"``) keep their quotes so they are never mistaken for
    unquoted orientation keywords.
    """
    words = _SQL_FETCH_WORD_RE.findall(_mask_sql_comments_preserve_offsets(sql))
    if not words or words[0].upper() != "FETCH":
        return None, None, None
    orientation: str | None = None
    i = 1
    while i < len(words):
        word = words[i].upper()
        if word in _SQL_FETCH_SKIP_WORDS:
            i += 1
        elif word in _SQL_FETCH_ORIENTATIONS:
            orientation = orientation or word
            i += 1
        elif word in _SQL_FETCH_POSITIONED:
            orientation = orientation or word
            i += 2  # the position operand
        else:
            break
    cursor: str | None = None
    if i < len(words):
        candidate = words[i]
        if (
            _SQL_CURSOR_IDENT_RE.fullmatch(candidate)
            and candidate.upper() not in _SQL_FETCH_NON_CURSOR_KEYWORDS
        ):
            cursor = candidate
    rows = _SQL_FETCH_ROWS_RE.search(_mask_sql_quotes_and_comments(sql))
    return orientation, cursor, int(rows.group(1)) if rows else None


_SQL_OPEN_RE = re.compile(rf"\bOPEN\s+({_SQL_CURSOR_IDENT})", re.IGNORECASE)
_SQL_CLOSE_RE = re.compile(rf"\bCLOSE\s+({_SQL_CURSOR_IDENT})", re.IGNORECASE)
# Positioned UPDATE/DELETE: ``... WHERE CURRENT OF C1`` names the cursor whose
# current row is changed.
_SQL_CURRENT_OF_RE = re.compile(
    rf"\bWHERE\s+CURRENT\s+OF\s+({_SQL_CURSOR_IDENT})", re.IGNORECASE
)
_SQL_PREPARE_RE = re.compile(
    r"PREPARE\s+([A-Za-z_][A-Za-z0-9_-]*)\s+FROM", re.IGNORECASE
)
_SQL_EXECUTE_RE = re.compile(r"EXECUTE\s+([A-Za-z_][A-Za-z0-9_-]*)", re.IGNORECASE)
_SQL_FOR_SELECT_RE = re.compile(r"FOR\s+(SELECT.+)", re.IGNORECASE | re.DOTALL)
_SQL_USING_VARS_RE = re.compile(r"\bUSING\s*" + _SQL_HV_LIST, re.IGNORECASE)
_SQL_SAVEPOINT_RE = re.compile(
    r"TO\s+(?:SAVEPOINT\s+)?([A-Za-z_][A-Za-z0-9_-]*)", re.IGNORECASE
)

# SQL keyword filter set (used in table extraction)
_SQL_KEYWORDS = frozenset(
    [
        "SELECT",
        "INSERT",
        "UPDATE",
        "DELETE",
        "WHERE",
        "INTO",
        "VALUES",
        "SET",
        "AND",
        "OR",
        "NULL",
        "NOT",
        "IN",
        "LIKE",
        # ``FROM TABLE(func(...))`` / ``FROM LATERAL (...)``: reserved words
        # that open a table-function or nested-table reference.
        "TABLE",
        "LATERAL",
    ]
)

# Keywords that terminate a FROM table list or can never be a table name in
# the tokenizer-based extraction (see _extract_tables_tokenized).
_SQL_TABLE_STOP_KEYWORDS = frozenset(
    {
        "WHERE",
        "GROUP",
        "ORDER",
        "HAVING",
        "ON",
        "UNION",
        "EXCEPT",
        "INTERSECT",
        "FETCH",
        "FOR",
        "WITH",
        "SET",
        "VALUES",
        "INNER",
        "LEFT",
        "RIGHT",
        "FULL",
        "OUTER",
        "CROSS",
        "JOIN",
        "AS",
        "USING",
        "OPTIMIZE",
        "AT",
    }
    | _SQL_KEYWORDS
)


# ---------------------------------------------------------------------------
# Light SQL tokenizer (literal/comment aware) used to derive additional
# structure (select columns, WHERE presence, multi-table extraction) on top
# of the pre-existing regex extraction. Deliberately not a full grammar.
# ---------------------------------------------------------------------------


# The text of a ``"..."`` delimited identifier that can stand in for it
# unquoted: what ``_SQL_TABLE_NAME`` and ``_scan_sql_tokens`` read as a name.
_SQL_DELIMITED_IDENT_RE = re.compile(r"[A-Za-z_$#@][A-Za-z0-9_$#@]*")

#: What table extraction reads in place of a delimited identifier that is not
#: identifier-shaped: a name, so a correlation name after it is still read as
#: one and a schema before it qualifies it, and every table name holding it is
#: dropped afterwards (#365).
_OPAQUE_NAME = "LUCILLE_OPAQUE_DELIMITED_NAME"


def _holds_opaque_name(name: str) -> bool:
    return _OPAQUE_NAME in name.upper()


def _consume_quoted_sql(text: str, pos: int) -> int:
    """Return index just past the quoted SQL literal opening at *pos*."""
    quote = text[pos]
    n = len(text)
    i = pos + 1
    while i < n:
        if text[i] == quote:
            if i + 1 < n and text[i + 1] == quote:
                i += 2
                continue
            return i + 1
        i += 1
    return i


def _is_line_comment_start(sql: str, pos: int) -> bool:
    """True when ``--`` at *pos* starts a SQL line comment (not COBOL hyphens)."""
    if not sql.startswith("--", pos):
        return False
    if pos == 0:
        return True
    prev = sql[pos - 1]
    return not (prev.isalnum() or prev in "_-:")


def _skip_sql_comment(sql: str, pos: int) -> int | None:
    """If a SQL ``--`` or ``/* ... */`` comment starts at *pos*, return the
    index just past it; otherwise return ``None``."""
    if _is_line_comment_start(sql, pos):
        newline = sql.find("\n", pos)
        return len(sql) if newline == -1 else newline
    if sql.startswith("/*", pos):
        end = sql.find("*/", pos + 2)
        return len(sql) if end == -1 else end + 2
    return None


def _mask_sql_comments_preserve_offsets(sql: str) -> str:
    """Replace ``-- ...`` and ``/* ... */`` SQL comments with spaces of the
    same length so character offsets into *sql* are preserved.

    Single-quoted literals (``'...'``) and double-quoted delimited identifiers
    (``"..."``) are skipped untouched so comment markers inside quotes are
    never altered.
    """
    if "--" not in sql and "/*" not in sql:
        return sql
    out = list(sql)
    i = 0
    n = len(sql)
    while i < n:
        if sql[i] in ("'", '"'):
            i = _consume_quoted_sql(sql, i)
            continue
        comment_end = _skip_sql_comment(sql, i)
        if comment_end is not None:
            out[i:comment_end] = [" "] * (comment_end - i)
            i = comment_end
            continue
        i += 1
    return "".join(out)


def _mask_sql_quotes_and_comments(sql: str) -> str:
    """Mask quoted SQL string literals (``'...'``), delimited identifiers
    (``"..."``), and SQL comments (``/* ... */``, ``-- ...``) so clause
    keyword searches match only unquoted SQL keywords.

    Quoted runs are replaced by a non-keyword placeholder token so adjacent
    unquoted words on either side of a quoted run are never glued together,
    while SQL comments become whitespace separators.
    """
    out: list[str] = []
    i = 0
    n = len(sql)
    while i < n:
        if sql[i] in ("'", '"'):
            i = _consume_quoted_sql(sql, i)
            out.append(" \x00 ")
            continue
        comment_end = _skip_sql_comment(sql, i)
        if comment_end is not None:
            i = comment_end
            out.append(" ")
            continue
        out.append(sql[i])
        i += 1
    return "".join(out)


def _match_declare_cursor(sql: str) -> tuple[str, int] | None:
    """Match a ``DECLARE <cursor> [...] CURSOR`` header at the start of *sql*,
    accepting ``/* ... */`` and ``-- ...\\n`` comments between header tokens.

    Returns ``(cursor_name, body_start_offset)`` with exact offsets into *sql*,
    preserving the original spelling of both the cursor name and query body.
    """
    masked = _mask_sql_comments_preserve_offsets(sql)
    leading = len(masked) - len(masked.lstrip())
    match = _SQL_DECLARE_CURSOR_RE.match(masked, leading)
    if not match:
        return None
    return sql[match.start(1) : match.end(1)], match.end()


def _mask_sql_for_cursor_search(sql: str) -> str:
    """Mask SQL comments, single-quoted string literals, and delimited
    identifier interiors while preserving character offsets.

    Comments become spaces, single-quoted literals (``'...'`` with ``''``)
    become NUL placeholders so keywords inside them never match, and
    double-quoted delimited identifiers keep their outer quotes with NUL
    interiors so ``"MY CURSOR"`` still matches cursor patterns while
    ``"WHERE CURRENT OF C1"`` never matches clause keywords.
    """
    if not any(tok in sql for tok in ("--", "/*", "'", '"')):
        return sql
    out = list(sql)
    i = 0
    n = len(sql)
    while i < n:
        ch = sql[i]
        if ch == "'":
            end = _consume_quoted_sql(sql, i)
            out[i:end] = ["\x00"] * (end - i)
            i = end
            continue
        if ch == '"':
            end = _consume_quoted_sql(sql, i)
            inner_end = end - 1 if end > i + 1 and sql[end - 1] == '"' else end
            out[i + 1 : inner_end] = ["\x00"] * max(0, inner_end - i - 1)
            i = end
            continue
        comment_end = _skip_sql_comment(sql, i)
        if comment_end is not None:
            out[i:comment_end] = [" "] * (comment_end - i)
            i = comment_end
            continue
        i += 1
    return "".join(out)


def _match_cursor_operand(pattern: re.Pattern[str], sql: str) -> str | None:
    """Search *sql* with comments, single-quoted literals, and delimited
    identifier interiors masked (preserving offsets) and slice group(1) from
    original *sql* so delimited cursor names preserve exact spelling."""
    masked = _mask_sql_for_cursor_search(sql)
    match = pattern.search(masked)
    return sql[match.start(1) : match.end(1)] if match else None


def _normalize_sql_table_name(raw: str) -> str:
    """Normalize a (possibly qualified) SQL table name: collapse spaces around
    unquoted dots and fold only unquoted identifier components to uppercase,
    preserving original case inside ``"..."`` delimited identifiers."""
    parts: list[str] = []
    for match in _SQL_TABLE_NAME_PART_RE.finditer(raw):
        quoted, unquoted = match.group(1), match.group(2)
        if quoted is not None:
            parts.append(quoted)
        elif unquoted is not None:
            parts.append(unquoted.upper())
        else:
            parts.append(".")
    return "".join(parts)


def _strip_sql_literals_and_comments(sql: str, opaque: str = " ") -> str:
    """Blank out string literals and SQL comments from *sql*.

    String literals (``'...'`` with doubled-quote escapes), ``--`` line
    comments, and ``/* ... */`` block comments are replaced by a single space
    so subsequent keyword/host-variable scans never match text inside them.
    A ``--`` immediately preceded by an identifier character is NOT treated
    as a comment (COBOL names may contain hyphens).

    A ``"..."`` run is a DB2 *delimited identifier* (APOSTSQL, the default),
    not a string: when its unescaped text is identifier-shaped it is kept,
    unquoted and verbatim, so ``FROM "PROD"."CUST"`` reads as
    ``FROM PROD.CUST`` (issue #597). One that is not identifier-shaped
    (``"MY TABLE"``) is still blanked -- no regex or token scan downstream
    could carry its spaces or punctuation as one name. Table extraction
    passes *opaque* = ``_OPAQUE_NAME`` to read a placeholder name there
    instead of a blank.
    """
    out: list[str] = []
    i = 0
    n = len(sql)
    while i < n:
        ch = sql[i]
        if ch in ("'", '"'):
            start = i + 1
            i = _consume_quoted_sql(sql, i)
            if ch == '"':
                inner = sql[start : i - 1].replace('""', '"')
                out.append(
                    inner if _SQL_DELIMITED_IDENT_RE.fullmatch(inner) else opaque
                )
                continue
            out.append(" ")
            continue
        comment_end = _skip_sql_comment(sql, i)
        if comment_end is not None:
            i = comment_end
            out.append(" ")
            continue
        out.append(ch)
        i += 1
    return "".join(out)


_SQL_WORD_RE = re.compile(r"[A-Za-z_][A-Za-z0-9_]*")

#: ``FROM FINAL TABLE (INSERT INTO T ...)`` / ``OLD TABLE (DELETE FROM T ...)``
#: / ``NEW TABLE (UPDATE T ...)``: a data-change-table-reference. ``FINAL``
#: is not a table, and the table the nested statement changes is.
_SQL_DATA_CHANGE_MARKER_RE = re.compile(
    r"(?<![\w:.-])(?:FINAL|NEW|OLD)\s+TABLE\s*(?=\()", re.IGNORECASE
)
_SQL_DATA_CHANGE_VERBS = frozenset({"INSERT", "UPDATE", "DELETE", "MERGE"})


def _blank_data_change_markers(sql: str) -> str:
    """Blank every ``FINAL|NEW|OLD TABLE`` before a data-change statement.

    What is left, ``FROM (INSERT INTO T ...)``, reads like a subquery: the
    FROM no longer names ``FINAL`` as a table.
    """
    return _SQL_DATA_CHANGE_MARKER_RE.sub(lambda m: " " * len(m.group(0)), sql)


def _extract_data_change_tables(
    tokens: list[tuple[str, int]],
) -> list[tuple[str, str]]:
    """``(verb, table)`` for every data-change statement nested in parentheses.

    ``SELECT ... FROM FINAL TABLE (INSERT INTO T8 ...)`` inserts into T8;
    only a data-change-table-reference can open a parenthesised group with
    INSERT/UPDATE/DELETE/MERGE.
    """
    found: list[tuple[str, str]] = []
    n = len(tokens)
    for i in range(n - 1):
        if tokens[i][0] != "(":
            continue
        verb, depth = tokens[i + 1]
        verb = verb.upper()
        if verb not in _SQL_DATA_CHANGE_VERBS:
            continue
        j = i + 2
        if verb in ("INSERT", "MERGE"):
            while j < n and tokens[j][1] >= depth and tokens[j][0].upper() != "INTO":
                j += 1
            j += 1
        elif verb == "DELETE" and j < n and tokens[j][0].upper() == "FROM":
            j += 1
        if j >= n or tokens[j][1] != depth or not _is_sql_word(tokens[j][0]):
            continue
        parts: list[str] = []
        while j < n and tokens[j][1] == depth and _is_sql_word(tokens[j][0]):
            parts.append(tokens[j][0])
            j += 1
            if not parts[-1].endswith("."):
                break
        name = "".join(parts)
        if name and name.upper() not in _SQL_TABLE_STOP_KEYWORDS:
            found.append((verb, name))
    return found


def _blank_function_argument_froms(sql: str) -> str:
    """Blank every ``FROM`` that separates a function's arguments.

    ``EXTRACT(YEAR FROM HIRE_DATE)``, ``TRIM(LEADING '0' FROM ACCT_NO)`` and
    ``SUBSTRING(NAME FROM 1 FOR 3)`` use FROM inside a parenthesised group
    that is not a subquery; the ``FROM table`` regexes read the column after
    it as a table. A FROM directly inside a group whose first word is not
    SELECT/WITH is replaced by spaces of the same length (a subquery's own
    FROM, and every top-level FROM, is kept). *sql* must already be scrubbed
    of literals and comments.
    """
    out = list(sql)
    # One entry per open parenthesis: is that group a subquery? ``None``
    # until its first word has been seen.
    groups: list[bool | None] = []
    i = 0
    n = len(sql)
    while i < n:
        ch = sql[i]
        if ch == "(":
            groups.append(None)
            i += 1
            continue
        if ch == ")":
            if groups:
                closed = groups.pop()
                # ``((SELECT ...) UNION SELECT ...)``: a group that opens
                # with a parenthesised subquery is itself a fullselect.
                if closed and groups and groups[-1] is None:
                    groups[-1] = True
            i += 1
            continue
        match = _SQL_WORD_RE.match(sql, i) if (ch.isalpha() or ch == "_") else None
        if match is None or (i > 0 and (sql[i - 1].isalnum() or sql[i - 1] in "_-:.")):
            i += 1
            continue
        word = match.group(0).upper()
        if groups:
            if groups[-1] is None:
                # A data-change statement (``FINAL TABLE (INSERT ...
                # SELECT ... FROM S)``) keeps its FROMs too.
                groups[-1] = word in ("SELECT", "WITH") or (
                    word in _SQL_DATA_CHANGE_VERBS
                )
            elif word == "FROM" and groups[-1] is False:
                out[i : match.end()] = " " * (match.end() - i)
        i = match.end()
    return "".join(out)


def _scan_sql_tokens(sql: str) -> list[tuple[str, int]]:
    """Tokenize literal/comment-scrubbed SQL into ``(token, paren_depth)``.

    Host variables keep their leading colon (``:WS-NAME``); an indicator form
    ``:WS-NAME:WS-IND`` yields two consecutive colon tokens. Identifier
    tokens may include dots and hyphens; other characters come out as
    single-character punctuation tokens. Whitespace is skipped.
    """
    tokens: list[tuple[str, int]] = []
    depth = 0
    i = 0
    n = len(sql)
    while i < n:
        ch = sql[i]
        if ch.isspace():
            i += 1
        elif ch == "(":
            tokens.append(("(", depth))
            depth += 1
            i += 1
        elif ch == ")":
            depth = max(0, depth - 1)
            tokens.append((")", depth))
            i += 1
        elif ch == ":":
            j = i + 1
            while j < n and (sql[j].isalnum() or sql[j] in "_-"):
                j += 1
            tokens.append((sql[i:j], depth))
            i = j
        elif ch.isalnum() or ch in "_$#@":
            j = i
            while j < n and (sql[j].isalnum() or sql[j] in "_-$#@."):
                j += 1
            tokens.append((sql[i:j], depth))
            i = j
        else:
            tokens.append((ch, depth))
            i += 1
    return tokens


def _is_sql_word(token: str) -> bool:
    """Return True for identifier-shaped tokens (not punctuation/host vars)."""
    return (
        bool(token)
        and not token.startswith(":")
        and (token[0].isalnum() or token[0] in "_$#@")
    )


def _tidy_sql_fragment(parts: list[str]) -> str:
    """Join scan tokens back into readable SQL fragment text."""
    text = " ".join(parts)
    for src, dst in ((" (", "("), ("( ", "("), (" )", ")"), (". ", "."), (" .", ".")):
        text = text.replace(src, dst)
    return text.strip()


def _extract_select_columns(tokens: list[tuple[str, int]]) -> list[str]:
    """Return the SELECT-list items of a SELECT statement's token scan.

    Items are split on top-level commas between ``SELECT`` and the first
    top-level ``INTO``/``FROM``. A leading ``DISTINCT``/``ALL`` qualifier is
    dropped. Returns ``[]`` when the scan does not start with SELECT.
    """
    if not tokens or tokens[0][0].upper() != "SELECT":
        return []
    columns: list[str] = []
    current: list[str] = []
    start = 1
    if (
        len(tokens) > 1
        and tokens[1][1] == 0
        and tokens[1][0].upper() in ("DISTINCT", "ALL")
    ):
        start = 2
    for token, depth in tokens[start:]:
        upper = token.upper()
        if depth == 0 and upper in ("INTO", "FROM"):
            break
        if depth == 0 and token == ",":
            if current:
                columns.append(_tidy_sql_fragment(current))
                current = []
            continue
        current.append(token)
    if current:
        columns.append(_tidy_sql_fragment(current))
    return columns


def _read_qualified_name(tokens: list[tuple[str, int]], index: int) -> tuple[str, int]:
    """Read a (possibly qualified) table name at *index*; return (name, next)."""
    parts: list[str] = []
    n = len(tokens)
    while index < n:
        token, depth = tokens[index]
        if depth != 0 or not _is_sql_word(token):
            break
        parts.append(token)
        index += 1
        if not token.endswith("."):
            break
    return "".join(parts), index


_CTE_MAIN_VERBS = ("SELECT", "INSERT", "UPDATE", "DELETE", "MERGE")


def _split_common_table_expressions(
    tokens: list[tuple[str, int]],
) -> tuple[list[str], int]:
    """Split a ``WITH name [(cols)] AS (...) [, ...] <statement>`` scan.

    Returns the CTE names and the index of the main statement's first token.
    A scan that does not start with ``WITH`` yields ``([], 0)``.
    """
    if not tokens or tokens[0][1] != 0 or tokens[0][0].upper() != "WITH":
        return [], 0
    names: list[str] = []
    n = len(tokens)
    i = 1
    while i < n:
        token, depth = tokens[i]
        if depth != 0 or not _is_sql_word(token):
            break
        if token.upper() in _CTE_MAIN_VERBS:
            return names, i
        names.append(token)
        i += 1
        # Optional column list, then AS, then the parenthesised body. Each
        # parenthesised group is its opening "(" at depth 0, the body at
        # depth >= 1 and its closing ")" back at depth 0.
        for _ in range(2):
            if i < n and tokens[i][0].upper() == "AS" and tokens[i][1] == 0:
                i += 1
            if i < n and tokens[i] == ("(", 0):
                i += 1
                while i < n and tokens[i] != (")", 0):
                    i += 1
                i += 1
        if i < n and tokens[i] == (",", 0):
            i += 1
            continue
        break
    return names, i


def _extract_tables_tokenized(
    tokens: list[tuple[str, int]], sql_type: str
) -> list[str]:
    """Tokenizer-based table extraction (multi-table FROM lists, JOINs).

    Complements the regex extraction: results are appended to
    ``ExecSQLStatement.tables`` only when not already present, so existing
    regex behaviour is preserved.
    """
    tables: list[str] = []

    def add(name: str) -> None:
        if name and name.upper() not in _SQL_TABLE_STOP_KEYWORDS and name not in tables:
            tables.append(name)

    def read_table_list(index: int) -> int:
        """Read ``table [AS alias][, table [AS alias]]...`` from *index*."""
        n = len(tokens)
        while True:
            name, index = _read_qualified_name(tokens, index)
            if not name or name.upper() in _SQL_TABLE_STOP_KEYWORDS:
                return index
            add(name)
            # Optional alias: AS alias | bare alias word.
            if index < n and tokens[index][1] == 0:
                token = tokens[index][0]
                upper = token.upper()
                if upper == "AS":
                    index += 1
                    if index < n and _is_sql_word(tokens[index][0]):
                        index += 1
                elif _is_sql_word(token) and upper not in _SQL_TABLE_STOP_KEYWORDS:
                    index += 1
            if index < n and tokens[index] == (",", 0):
                index += 1
                continue
            return index

    from_types = (
        SQLStatementType.SELECT,
        SQLStatementType.DELETE,
        SQLStatementType.DECLARE_CURSOR,
    )
    n = len(tokens)
    i = 0
    insert_into_pending = sql_type in (SQLStatementType.INSERT, SQLStatementType.MERGE)
    while i < n:
        token, depth = tokens[i]
        if depth == 0:
            upper = token.upper()
            if upper == "FROM" and sql_type in from_types:
                i = read_table_list(i + 1)
                continue
            if upper == "JOIN":
                name, j = _read_qualified_name(tokens, i + 1)
                add(name)
                i = max(j, i + 1)
                continue
            if upper == "INTO" and insert_into_pending:
                name, j = _read_qualified_name(tokens, i + 1)
                add(name)
                insert_into_pending = False
                i = max(j, i + 1)
                continue
            if upper == "USING" and sql_type == SQLStatementType.MERGE:
                # MERGE ... USING table: the source (a parenthesised
                # subquery or VALUES list has no name here).
                name, j = _read_qualified_name(tokens, i + 1)
                add(name)
                i = max(j, i + 1)
                continue
            if upper == "UPDATE" and sql_type == SQLStatementType.UPDATE and i == 0:
                name, j = _read_qualified_name(tokens, i + 1)
                add(name)
                i = max(j, i + 1)
                continue
            if (
                upper == "DELETE"
                and sql_type == SQLStatementType.DELETE
                and i == 0
                and i + 1 < n
                and tokens[i + 1][0].upper() != "FROM"
            ):
                # ``DELETE T WHERE ...``: DB2 makes FROM optional.
                name, j = _read_qualified_name(tokens, i + 1)
                add(name)
                i = max(j, i + 1)
                continue
        i += 1
    return tables


@dataclass
class SQLStatementInfo:
    """Structured information about a parsed SQL statement."""

    table: str | None = None
    query: str | None = None
    cursor: str | None = None

    def to_dict(self) -> dict[str, Any]:
        """Convert to dictionary representation."""
        return {"table": self.table, "query": self.query, "cursor": self.cursor}


class SQLStatementType:
    """SQL statement type constants."""

    SELECT: ClassVar[str] = "SELECT"
    INSERT: ClassVar[str] = "INSERT"
    UPDATE: ClassVar[str] = "UPDATE"
    DELETE: ClassVar[str] = "DELETE"
    #: ``TRUNCATE [TABLE] t``: deletes every row of its one table.
    TRUNCATE: ClassVar[str] = "TRUNCATE"
    MERGE: ClassVar[str] = "MERGE"
    DECLARE_CURSOR: ClassVar[str] = "DECLARE CURSOR"
    DECLARE_TABLE: ClassVar[str] = "DECLARE TABLE"
    OPEN_CURSOR: ClassVar[str] = "OPEN"
    FETCH: ClassVar[str] = "FETCH"
    CLOSE_CURSOR: ClassVar[str] = "CLOSE"
    COMMIT: ClassVar[str] = "COMMIT"
    ROLLBACK: ClassVar[str] = "ROLLBACK"
    PREPARE: ClassVar[str] = "PREPARE"
    EXECUTE: ClassVar[str] = "EXECUTE"
    INCLUDE: ClassVar[str] = "INCLUDE"
    WHENEVER: ClassVar[str] = "WHENEVER"
    #: ``LOCK TABLE t IN SHARE|EXCLUSIVE MODE``: names its one table.
    LOCK_TABLE: ClassVar[str] = "LOCK TABLE"
    #: ``SET :hv = expression``: an assignment to host variables.
    SET: ClassVar[str] = "SET"
    UNKNOWN: ClassVar[str] = "UNKNOWN"


# ---------------------------------------------------------------------------
# DB2 column definition (produced by DCLGEN)
# ---------------------------------------------------------------------------


# Mapping from DB2 type name (upper-cased) to a function that returns the
# equivalent COBOL picture string given (length, precision, scale) parameters.
# Returns None for types that have no simple picture equivalent (e.g. BLOB).
def _db2_pic_char(length: int | None, _prec: int | None, _scale: int | None) -> str:
    n = length or 1
    return f"X({n})"


def _db2_pic_varchar(length: int | None, _prec: int | None, _scale: int | None) -> str:
    # VARCHAR is represented as a group with a 2-byte length prefix in DCLGEN
    n = length or 1
    return f"X({n})"  # simplified; full form is a 49-level group


def _db2_pic_integer(_l: int | None, _p: int | None, _s: int | None) -> str:
    return "S9(9)"


def _db2_pic_smallint(_l: int | None, _p: int | None, _s: int | None) -> str:
    return "S9(4)"


def _db2_pic_bigint(_l: int | None, _p: int | None, _s: int | None) -> str:
    return "S9(18)"


def _db2_pic_decimal(_l: int | None, precision: int | None, scale: int | None) -> str:
    # A bare DB2 DECIMAL is DECIMAL(5,0).
    p = precision or 5
    s = scale or 0
    if p <= 0:
        raise ValueError(f"Invalid DECIMAL precision: {p}")
    if s < 0:
        raise ValueError(f"Invalid DECIMAL scale: {s}")
    if s > p:
        raise ValueError(
            f"Invalid DECIMAL definition: scale ({s}) cannot exceed precision ({p})"
        )
    if s > 0:
        integer_digits = p - s
        if integer_digits == 0:
            return f"SV9({s})"
        return f"S9({integer_digits})V9({s})"
    return f"S9({p})"


#: DB2 ``FLOAT(n)`` is single precision (REAL) for n in 1..21 and double
#: precision for 22..53; a bare ``FLOAT`` is ``FLOAT(53)`` -- double.
_DB2_FLOAT_SINGLE_MAX_PRECISION = 21


def _db2_float_usage(precision: int | None) -> str:
    if precision is not None and precision <= _DB2_FLOAT_SINGLE_MAX_PRECISION:
        return "COMP-1"
    return "COMP-2"


def _db2_pic_float(_l: int | None, precision: int | None, _s: int | None) -> str:
    # Not a PIC, but the conventional usage annotation.
    return _db2_float_usage(precision)


def _db2_pic_real(_l: int | None, _p: int | None, _s: int | None) -> str:
    return "COMP-1"  # single-precision


def _db2_pic_double(_l: int | None, _p: int | None, _s: int | None) -> str:
    return "COMP-2"  # double-precision


def _db2_pic_date(_l: int | None, _p: int | None, _s: int | None) -> str:
    return "X(10)"


def _db2_pic_time(_l: int | None, _p: int | None, _s: int | None) -> str:
    return "X(8)"


def _db2_pic_timestamp(length: int | None, _p: int | None, _s: int | None) -> str:
    # *length* is the string length of TIMESTAMP(p) (see _timestamp_length);
    # the default TIMESTAMP(6) is 26 characters.
    return f"X({length or 26})"


def _timestamp_length(fraction_digits: int) -> int:
    """String length of ``TIMESTAMP(p)``: ``yyyy-mm-dd-hh.mm.ss[.f...]``."""
    return 19 if fraction_digits == 0 else 20 + fraction_digits


def _db2_pic_clob(length: int | None, _p: int | None, _s: int | None) -> str:
    n = length or 1
    return f"X({n})"


_Db2PicFn = Callable[[int | None, int | None, int | None], str]

_DB2_TYPE_MAP: dict[str, _Db2PicFn] = {
    "CHAR": _db2_pic_char,
    "CHARACTER": _db2_pic_char,
    "VARCHAR": _db2_pic_varchar,
    "CHAR VARYING": _db2_pic_varchar,
    "CHARACTER VARYING": _db2_pic_varchar,
    "INTEGER": _db2_pic_integer,
    "INT": _db2_pic_integer,
    "SMALLINT": _db2_pic_smallint,
    "BIGINT": _db2_pic_bigint,
    "DECIMAL": _db2_pic_decimal,
    "DEC": _db2_pic_decimal,
    "NUMERIC": _db2_pic_decimal,
    "NUM": _db2_pic_decimal,
    "FLOAT": _db2_pic_float,
    "REAL": _db2_pic_real,
    "DOUBLE": _db2_pic_double,
    "DATE": _db2_pic_date,
    "TIME": _db2_pic_time,
    "TIMESTAMP": _db2_pic_timestamp,
    "CLOB": _db2_pic_clob,
}

# DB2 numeric types that require COMP-3 storage in DCLGEN-generated copybooks
_DB2_COMP3_TYPES = frozenset({"DECIMAL", "DEC", "NUMERIC", "NUM"})
# DB2 numeric types that require COMP (binary) storage
_DB2_COMP_TYPES = frozenset({"INTEGER", "INT", "SMALLINT", "BIGINT"})
# DB2 float types (usage annotation rather than PIC)
_DB2_FLOAT_TYPES = frozenset({"FLOAT", "REAL", "DOUBLE"})
# DB2 character-like types
_DB2_CHAR_TYPES = frozenset(
    {
        "CHAR",
        "CHARACTER",
        "VARCHAR",
        "CHAR VARYING",
        "CHARACTER VARYING",
        "CLOB",
        "DATE",
        "TIME",
        "TIMESTAMP",
    }
)


def db2_type_to_cobol_pic(
    db2_type: str,
    length: int | None = None,
    precision: int | None = None,
    scale: int | None = None,
) -> str | None:
    """Map a DB2 column type to a COBOL PICTURE string.

    Args:
        db2_type: DB2 data type keyword (e.g. ``"CHAR"``, ``"DECIMAL"``).
        length: Length parameter for CHAR / VARCHAR columns.
        precision: Total digits for DECIMAL / NUMERIC columns.
        scale: Decimal digits for DECIMAL / NUMERIC columns.

    Returns:
        A COBOL picture string (e.g. ``"X(30)"``, ``"S9(7)V9(2)"``),
        or *None* for types without a direct picture equivalent (BLOB, etc.).
    """
    fn = _DB2_TYPE_MAP.get(" ".join(db2_type.upper().split()))
    if fn is None:
        return None
    return fn(length, precision, scale)


def db2_type_to_cobol_usage(db2_type: str, precision: int | None = None) -> str:
    """Return the COBOL USAGE clause string for a DB2 column type.

    Returns ``"DISPLAY"`` for character types, ``"COMP-3"`` for packed decimal,
    ``"COMP"`` for binary integer types, ``"COMP-1"`` / ``"COMP-2"`` for floats.
    *precision* is ``n`` of ``FLOAT(n)``: 1..21 is single precision, 22..53
    (and a bare ``FLOAT``, which is ``FLOAT(53)``) double.
    """
    upper = db2_type.upper()
    if upper in _DB2_COMP3_TYPES:
        return "COMP-3"
    if upper in _DB2_COMP_TYPES:
        return "COMP"
    if upper == "FLOAT":
        return _db2_float_usage(precision)
    if upper == "REAL":
        return "COMP-1"
    if upper == "DOUBLE":
        return "COMP-2"
    return "DISPLAY"


@dataclass
class DB2ColumnDefinition:
    """A single column definition from a DB2 DECLARE TABLE (DCLGEN output).

    Attributes:
        name: Column name as it appears in the DB2 catalog.
        db2_type: DB2 data type keyword (upper-cased), e.g. ``"CHAR"``.
        length: Length for CHAR / VARCHAR columns, and the string length of
            a ``TIMESTAMP(p)`` column (19, or 20 + p); ``None`` otherwise.
        precision: Total digits for DECIMAL / NUMERIC, binary digits for
            ``FLOAT(n)``; ``None`` otherwise.
        scale: Decimal places for DECIMAL / NUMERIC; ``None`` otherwise.
        nullable: ``True`` if the column accepts NULL (default); ``False``
            when ``NOT NULL`` is declared.
        cobol_picture: COBOL PICTURE string derived from the DB2 type,
            computed automatically on construction.
        cobol_usage: COBOL USAGE clause string (e.g. ``"COMP-3"``).
    """

    name: str
    db2_type: str
    length: int | None = None
    precision: int | None = None
    scale: int | None = None
    nullable: bool = True
    cobol_picture: str | None = field(init=False)
    cobol_usage: str = field(init=False)

    def __post_init__(self) -> None:
        self.cobol_picture = db2_type_to_cobol_pic(
            self.db2_type, self.length, self.precision, self.scale
        )
        self.cobol_usage = db2_type_to_cobol_usage(self.db2_type, self.precision)

    def to_dict(self) -> dict[str, Any]:
        """Serialise to a plain dictionary."""
        return {
            "name": self.name,
            "db2_type": self.db2_type,
            "length": self.length,
            "precision": self.precision,
            "scale": self.scale,
            "nullable": self.nullable,
            "cobol_picture": self.cobol_picture,
            "cobol_usage": self.cobol_usage,
        }


class ExecSQLStatement(CobolStatement):
    """AST node for EXEC SQL statements with enhanced parsing.

    Provides structured output with table, query, and cursor information
    as well as comprehensive host variable detection.
    """

    def __init__(self, location: SourceLocation):
        super().__init__("EXEC-SQL", location)
        self.sql_text: str = ""
        self._sql_type: str = SQLStatementType.UNKNOWN
        self.host_variables: list[str] = []
        self.null_indicators: list[str] = []
        self.tables: list[str] = []
        self.cursor_name: str | None = None
        self.prepared_statement_name: str | None = None
        self.into_variables: list[str] = []
        #: SELECT-list items (tokenizer-derived; populated for SELECT only).
        self.select_columns: list[str] = []
        #: True when a top-level WHERE clause is present.
        self.where_present: bool = False
        #: ``(verb, table)`` for every data-change statement nested in a
        #: data-change-table-reference (``FROM FINAL TABLE (INSERT INTO T
        #: ...)``): tables the statement writes although it is a SELECT.
        self.data_change_tables: list[tuple[str, str]] = []

    @property
    def sql_type(self) -> str:
        """Return SQL type (SELECT, INSERT, UPDATE, DELETE, etc.)."""
        return self._sql_type

    def set_sql_text(self, sql_text: str) -> None:
        """Set the SQL statement text and parse its components."""
        self.sql_text = sql_text.strip()
        self._parse_sql_statement()

    def _parse_sql_statement(self) -> None:
        """Parse the SQL statement to extract type, tables, host variables, etc."""
        if not self.sql_text:
            return

        # Determine SQL type (preserve newlines so ``--`` comments terminate)
        self._sql_type = self._determine_sql_type(self.sql_text.upper())

        # Scans below must never match inside string literals, comments, or
        # a delimited cursor name in a DECLARE CURSOR header.
        scan_sql = _body_sql_for_scan(self.sql_text, self._sql_type)
        scrubbed = _strip_sql_literals_and_comments(scan_sql)

        # Extract host variables (:variable_name)
        self._extract_host_variables(scrubbed)

        # ``FROM FINAL TABLE (INSERT INTO T ...)``: FINAL is not a table.
        table_sql = _blank_data_change_markers(
            _strip_sql_literals_and_comments(scan_sql, opaque=_OPAQUE_NAME)
        )
        tokens = _scan_sql_tokens(table_sql)
        self.data_change_tables = _extract_data_change_tables(tokens)

        # ``WITH cte AS (...) SELECT ...``: the statement is its main verb,
        # and the CTE names are not tables.
        cte_names, main_start = _split_common_table_expressions(tokens)
        if cte_names and self._sql_type == SQLStatementType.UNKNOWN:
            main = tokens[main_start][0].upper() if main_start < len(tokens) else ""
            self._sql_type = self._determine_sql_type(main)
        main_tokens = tokens[main_start:]
        if self._sql_type == SQLStatementType.DECLARE_CURSOR:
            # ``DECLARE C1 CURSOR FOR WITH cte AS (...) SELECT ...``: the
            # cursor's CTE names are not tables either.
            for k in range(len(tokens) - 1):
                if tokens[k][1] == 0 and tokens[k][0].upper() == "FOR":
                    cte_names = _split_common_table_expressions(tokens[k + 1 :])[0]
                    break
        elif self._sql_type == SQLStatementType.INSERT and not cte_names:
            # ``INSERT INTO T [(cols)] WITH cte AS (...) SELECT ...``: the
            # fullselect's CTE names are not tables either (#88). Only a
            # WITH followed by a SELECT counts (not ``WITH UR``).
            for k in range(1, len(tokens)):
                if tokens[k][1] == 0 and tokens[k][0].upper() == "WITH":
                    rest = tokens[k:]
                    names, start = _split_common_table_expressions(rest)
                    if start < len(rest) and rest[start][0].upper() == "SELECT":
                        cte_names = names
                    break

        # Extract table names (regex pass — preserved for compatibility)
        self._extract_tables(_blank_function_argument_froms(table_sql))

        # Tokenizer pass: adds structure the regexes miss (multi-table FROM
        # lists, JOIN chains, SELECT columns, WHERE presence).
        tokenized = _extract_tables_tokenized(main_tokens, self._sql_type)
        for table in tokenized:
            if table not in self.tables:
                self.tables.append(table)
        if cte_names:
            ctes = {name.upper() for name in cte_names}
            self.tables = [t for t in self.tables if t.upper() not in ctes]
        if (
            self._sql_type in (SQLStatementType.MERGE, SQLStatementType.DELETE)
            and tokenized
        ):
            # The MERGE target (read by the tokenizer from ``MERGE INTO``),
            # or the DELETE target (``DELETE [FROM] T``), leads, ahead of
            # the tables its subqueries read.
            target = tokenized[0]
            self.tables = [target] + [t for t in self.tables if t != target]
        for _verb, table in self.data_change_tables:
            if table not in self.tables:
                self.tables.append(table)
        self.select_columns = (
            _extract_select_columns(main_tokens)
            if self._sql_type == SQLStatementType.SELECT
            else []
        )
        self._drop_opaque_names()
        self.where_present = any(
            depth == 0 and token.upper() == "WHERE" for token, depth in tokens
        )

        # Extract INTO variables
        self._extract_into_variables(scrubbed)

        # Extract cursor name if applicable
        self._extract_cursor_info(self.sql_text)

    def _drop_opaque_names(self) -> None:
        """Drop every table, data-change table and SELECT column that holds
        the placeholder of a delimited name no scan can carry (#365)."""
        self.tables = [t for t in self.tables if not _holds_opaque_name(t)]
        self.data_change_tables = [
            (verb, t)
            for verb, t in self.data_change_tables
            if not _holds_opaque_name(t)
        ]
        self.select_columns = [
            c for c in self.select_columns if not _holds_opaque_name(str(c))
        ]

    def _determine_sql_type(self, upper_sql: str) -> str:
        """Determine the type of SQL statement."""
        # Check for cursor operations first
        if upper_sql.startswith("DECLARE"):
            if _match_declare_cursor(upper_sql) is not None:
                return SQLStatementType.DECLARE_CURSOR
            if _SQL_DECLARE_TABLE_RE.match(upper_sql):
                return SQLStatementType.DECLARE_TABLE
        if upper_sql.startswith("FETCH"):
            return SQLStatementType.FETCH
        elif upper_sql.startswith("OPEN"):
            return SQLStatementType.OPEN_CURSOR
        elif upper_sql.startswith("CLOSE"):
            return SQLStatementType.CLOSE_CURSOR

        # DML statements
        if upper_sql.startswith("SELECT"):
            return SQLStatementType.SELECT
        elif upper_sql.startswith("INSERT"):
            return SQLStatementType.INSERT
        elif upper_sql.startswith("UPDATE"):
            return SQLStatementType.UPDATE
        elif upper_sql.startswith("DELETE"):
            return SQLStatementType.DELETE
        elif re.match(r"TRUNCATE\b", upper_sql):
            return SQLStatementType.TRUNCATE
        elif upper_sql.startswith("MERGE"):
            return SQLStatementType.MERGE

        # Transaction control
        if upper_sql.startswith("COMMIT"):
            return SQLStatementType.COMMIT
        elif upper_sql.startswith("ROLLBACK"):
            return SQLStatementType.ROLLBACK

        # Dynamic SQL
        if upper_sql.startswith("PREPARE"):
            return SQLStatementType.PREPARE
        elif upper_sql.startswith("EXECUTE"):
            return SQLStatementType.EXECUTE

        # Other
        if upper_sql.startswith("INCLUDE"):
            return SQLStatementType.INCLUDE
        elif upper_sql.startswith("WHENEVER"):
            return SQLStatementType.WHENEVER
        elif _SQL_LOCK_TABLE_RE.match(upper_sql):
            return SQLStatementType.LOCK_TABLE
        elif _SQL_SET_HOST_RE.match(upper_sql):
            return SQLStatementType.SET

        return SQLStatementType.UNKNOWN

    def _extract_host_variables(self, sql: str) -> None:
        """Extract host variables prefixed with colon."""
        matches = _SQL_HOST_VAR_RE.findall(sql)

        for var in matches:
            if var.upper() not in ["NULL", "INDICATOR"]:
                if var not in self.host_variables:
                    self.host_variables.append(var)

        # Extract null indicators (either :var:indicator or INDICATOR :var)
        indicator_matches = _SQL_INDICATOR_RE.findall(sql)
        for _var, indicator in indicator_matches:
            if indicator not in self.null_indicators:
                self.null_indicators.append(indicator)

        # Also check for INDICATOR keyword pattern
        indicator_keyword_matches = _SQL_INDICATOR_KW_RE.findall(sql)
        for indicator in indicator_keyword_matches:
            if indicator not in self.null_indicators:
                self.null_indicators.append(indicator)

    def _extract_tables(self, sql: str) -> None:
        """Extract table names from the SQL statement."""
        # Use pre-compiled patterns based on SQL type
        compiled_patterns = []

        if self._sql_type == SQLStatementType.SELECT or (
            self._sql_type in (SQLStatementType.UNKNOWN, SQLStatementType.SET)
            and _SQL_ASSIGNMENT_RE.match(sql)
        ):
            # SET / VALUES: only reads, never a write target.
            compiled_patterns.append(_SQL_FROM_TABLE_RE)
            compiled_patterns.append(_SQL_JOIN_TABLE_RE)

        elif self._sql_type == SQLStatementType.INSERT:
            # The target first, then what an ``INSERT ... SELECT`` reads.
            compiled_patterns.append(_SQL_INTO_TABLE_RE)
            compiled_patterns.append(_SQL_FROM_TABLE_RE)
            compiled_patterns.append(_SQL_JOIN_TABLE_RE)

        elif self._sql_type == SQLStatementType.UPDATE:
            # The target first, then what a ``SET``/``WHERE`` subquery reads.
            compiled_patterns.append(_SQL_UPDATE_TABLE_RE)
            compiled_patterns.append(_SQL_FROM_TABLE_RE)
            compiled_patterns.append(_SQL_JOIN_TABLE_RE)

        elif self._sql_type == SQLStatementType.DELETE:
            compiled_patterns.append(_SQL_FROM_TABLE_RE)

        elif self._sql_type == SQLStatementType.TRUNCATE:
            compiled_patterns.append(_SQL_TRUNCATE_TABLE_RE)

        elif self._sql_type == SQLStatementType.LOCK_TABLE:
            compiled_patterns.append(_SQL_LOCK_TABLE_RE)

        elif self._sql_type == SQLStatementType.MERGE:
            # Tables read by a ``USING (SELECT ... FROM t)`` source.
            compiled_patterns.append(_SQL_FROM_TABLE_RE)
            compiled_patterns.append(_SQL_JOIN_TABLE_RE)

        elif self._sql_type == SQLStatementType.DECLARE_CURSOR:
            compiled_patterns.append(_SQL_FROM_TABLE_RE)
            compiled_patterns.append(_SQL_JOIN_TABLE_RE)

        elif self._sql_type == SQLStatementType.DECLARE_TABLE:
            # Table name is extracted by DeclareTableStatement directly
            pass

        elif self._sql_type == SQLStatementType.FETCH:
            pass

        for pattern in compiled_patterns:
            matches = pattern.findall(sql)
            for table in matches:
                if table.upper() not in _SQL_KEYWORDS:
                    if table not in self.tables:
                        self.tables.append(table)

    def _extract_into_variables(self, sql: str) -> None:
        """Extract variables from INTO clause."""
        match = _SQL_INTO_VARS_RE.search(sql)
        if match:
            into_clause = match.group(1)
            vars_matches = _SQL_HOST_VAR_RE.findall(into_clause)
            self.into_variables = vars_matches

    def _extract_cursor_info(self, sql: str) -> None:
        """Extract cursor name if this is a cursor-related statement."""
        if self._sql_type == SQLStatementType.DECLARE_CURSOR:
            header = _match_declare_cursor(sql)
            if header:
                self.cursor_name = header[0]

        elif self._sql_type == SQLStatementType.FETCH:
            self.cursor_name = _parse_fetch_clause(sql)[1]

        elif self._sql_type == SQLStatementType.OPEN_CURSOR:
            self.cursor_name = _match_cursor_operand(_SQL_OPEN_RE, sql)

        elif self._sql_type == SQLStatementType.CLOSE_CURSOR:
            self.cursor_name = _match_cursor_operand(_SQL_CLOSE_RE, sql)

        elif self._sql_type in (SQLStatementType.UPDATE, SQLStatementType.DELETE):
            self.cursor_name = _match_cursor_operand(_SQL_CURRENT_OF_RE, sql)

        # Check for PREPARE statement
        if self._sql_type == SQLStatementType.PREPARE:
            match = _SQL_PREPARE_RE.search(sql)
            if match:
                self.prepared_statement_name = match.group(1)

        elif self._sql_type == SQLStatementType.EXECUTE:
            match = _SQL_EXECUTE_RE.search(sql)
            if match:
                self.prepared_statement_name = match.group(1)

    def get_structured_output(self) -> SQLStatementInfo:
        """Get structured output with table, query, and cursor fields."""
        result = SQLStatementInfo()

        # Set table (primary table for the operation)
        if self.tables:
            result.table = self.tables[0]

        # Set query or cursor based on statement type
        if self._sql_type in [
            SQLStatementType.FETCH,
            SQLStatementType.OPEN_CURSOR,
            SQLStatementType.CLOSE_CURSOR,
        ]:
            # For cursor operations, output goes to cursor field
            if self.cursor_name:
                result.cursor = f"{self._sql_type} {self.cursor_name}"
                if self._sql_type == SQLStatementType.FETCH and self.into_variables:
                    result.cursor = f"FETCH :{','.join(self.into_variables)} FROM {self.cursor_name}"
        elif self._sql_type == SQLStatementType.DECLARE_CURSOR:
            # For DECLARE CURSOR, both query and cursor are relevant
            result.cursor = f"DECLARE {self.cursor_name} CURSOR"
            # Extract the SELECT portion from the body after the header
            body = _cursor_body_sql(self.sql_text)
            masked_body = _mask_sql_comments_preserve_offsets(body)
            match = _SQL_FOR_SELECT_RE.search(masked_body)
            if match:
                result.query = body[match.start(1) : match.end(1)].strip()
        else:
            # For regular DML statements, output goes to query field
            result.query = self.sql_text

        return result

    def to_dict(self) -> dict[str, Any]:
        """Convert to dictionary representation."""
        result = super().to_dict()
        structured = self.get_structured_output()
        result.update(
            {
                "sql_text": self.sql_text,
                "sql_type": self.sql_type,
                "host_variables": self.host_variables,
                "null_indicators": self.null_indicators,
                "tables": self.tables,
                "cursor_name": self.cursor_name,
                "prepared_statement_name": self.prepared_statement_name,
                "into_variables": self.into_variables,
                "select_columns": self.select_columns,
                "where_present": self.where_present,
                "structured_output": structured.to_dict(),
            }
        )
        return result


class DeclareCursorStatement(ExecSQLStatement):
    """AST node specifically for DECLARE CURSOR statements."""

    def __init__(self, location: SourceLocation):
        super().__init__(location)
        self.statement_type = "DECLARE-CURSOR"
        self.select_statement: str | None = None
        self.cursor_options: list[str] = []  # WITH HOLD, FOR UPDATE, etc.

    def set_select_statement(self, select_sql: str) -> None:
        """Set the SELECT statement for the cursor."""
        self.select_statement = select_sql.strip()
        # Parse tables from the SELECT
        self._extract_tables_from_select(select_sql)

    def _extract_tables_from_select(self, sql: str) -> None:
        """Extract tables from the cursor's SELECT statement."""
        compiled_patterns = [_SQL_FROM_TABLE_RE, _SQL_JOIN_TABLE_RE]
        sql = _blank_function_argument_froms(
            _blank_data_change_markers(
                _strip_sql_literals_and_comments(sql, opaque=_OPAQUE_NAME)
            )
        )
        for pattern in compiled_patterns:
            matches = pattern.findall(sql)
            for table in matches:
                if _holds_opaque_name(table):
                    continue
                if table.upper() not in ["SELECT", "WHERE", "AND", "OR", "NOT", "IN"]:
                    if table not in self.tables:
                        self.tables.append(table)

    def add_cursor_option(self, option: str) -> None:
        """Add a cursor option (WITH HOLD, FOR UPDATE, etc.)."""
        if option not in self.cursor_options:
            self.cursor_options.append(option)

    def get_structured_output(self) -> SQLStatementInfo:
        """Get structured output for DECLARE CURSOR."""
        result = SQLStatementInfo()
        result.cursor = f"DECLARE {self.cursor_name} CURSOR"
        if self.select_statement:
            result.query = self.select_statement
        if self.tables:
            result.table = self.tables[0]
        return result

    def to_dict(self) -> dict[str, Any]:
        """Convert to dictionary representation."""
        result = super().to_dict()
        result.update(
            {
                "select_statement": self.select_statement,
                "cursor_options": self.cursor_options,
            }
        )
        return result


def _split_sql_columns(col_block: str) -> list[str]:
    """Split a DECLARE TABLE column block on top-level commas, respecting
    nested parentheses (e.g. ``DECIMAL(10, 2)``), quoted literals/identifiers
    (e.g. ``DEFAULT 'A, B'``), and SQL comments (replaced by whitespace)."""
    col_defs: list[str] = []
    buf: list[str] = []
    depth = 0
    i = 0
    n = len(col_block)
    while i < n:
        ch = col_block[i]
        if ch in ("'", '"'):
            end = _consume_quoted_sql(col_block, i)
            buf.append(col_block[i:end])
            i = end
            continue
        comment_end = _skip_sql_comment(col_block, i)
        if comment_end is not None:
            buf.append(" ")
            i = comment_end
            continue
        if ch == "(":
            depth += 1
            buf.append(ch)
        elif ch == ")":
            depth -= 1
            buf.append(ch)
        elif ch == "," and depth == 0:
            frag = "".join(buf).strip()
            if frag:
                col_defs.append(frag)
            buf.clear()
        else:
            buf.append(ch)
        i += 1
    tail = "".join(buf).strip()
    if tail:
        col_defs.append(tail)
    return col_defs


def _cursor_body_sql(sql: str) -> str:
    """Return the portion of a ``DECLARE ... CURSOR`` statement after its
    matched declaration header so keywords inside a delimited cursor name
    (e.g. ``DECLARE "SELECT" CURSOR`` or ``DECLARE "FROM" CURSOR``) are never
    scanned as query syntax."""
    header = _match_declare_cursor(sql)
    return sql[header[1] :] if header else sql.lstrip()


def _body_sql_for_scan(sql: str, sql_type: str) -> str:
    """Return the slice of *sql* to scan for query tables, host variables,
    and clauses (excluding the ``DECLARE ... CURSOR`` header)."""
    if sql_type != SQLStatementType.DECLARE_CURSOR:
        return sql
    return _cursor_body_sql(sql)


def _extract_declare_table_column_block(sql_text: str) -> str | None:
    """Return the column-list text inside ``(...)`` after the matched
    ``DECLARE <table> TABLE`` header, or ``None`` if absent."""
    stripped = sql_text.lstrip()
    header = _SQL_DECLARE_TABLE_RE.match(stripped)
    search_from = header.end() if header else 0
    paren_start = stripped.find("(", search_from)
    paren_end = stripped.rfind(")")
    if paren_start == -1 or paren_end <= paren_start:
        return None
    return stripped[paren_start + 1 : paren_end]


class DeclareTableStatement(ExecSQLStatement):
    """AST node for EXEC SQL DECLARE tablename TABLE (...) END-EXEC.

    This is the output of the IBM DB2 DCLGEN utility, which generates a
    ``DECLARE TABLE`` SQL block together with a matching COBOL 01-level
    structure in the DATA DIVISION.  Parsing this block lets the host-variable
    resolver correlate :host-var references in DML statements with their DB2
    column type.

    Attributes:
        table_name: DB2 table name as declared (unquoted parts upper-cased;
            delimited identifiers preserve original case).
        columns: Ordered list of :class:`DB2ColumnDefinition` objects.
    """

    def __init__(self, location: SourceLocation):
        super().__init__(location)
        self.statement_type = "DECLARE-TABLE"
        self.table_name: str | None = None
        self.columns: list[DB2ColumnDefinition] = []

    # ------------------------------------------------------------------
    # Column parsing
    # ------------------------------------------------------------------

    def _parse_columns(self, sql_text: str) -> None:
        """Extract column definitions from the SQL text.

        Expects the normalized SQL text of a DECLARE TABLE statement.
        The column block is the parenthesised list after TABLE.
        """
        col_block = _extract_declare_table_column_block(sql_text)
        if col_block is None:
            return
        col_defs = _split_sql_columns(col_block)

        for col_text in col_defs:
            col_text = col_text.strip()
            if not col_text:
                continue
            m = _SQL_COLUMN_DEF_RE.match(col_text)
            if not m:
                continue
            col_name = m.group(1)
            db2_type = " ".join(m.group(2).upper().split())
            raw_len = m.group(3)
            raw_scale = m.group(4)
            not_null_flag = m.group(5)

            length: int | None = None
            precision: int | None = None
            scale: int | None = None

            upper_type = db2_type
            if upper_type == "TIMESTAMP":
                # TIMESTAMP(p): p is fractional-second digits, not a length.
                length = _timestamp_length(int(raw_len)) if raw_len else None
            elif upper_type in _DB2_CHAR_TYPES:
                length = int(raw_len) if raw_len else None
            elif upper_type in _DB2_COMP3_TYPES:
                precision = int(raw_len) if raw_len else None
                scale = int(raw_scale) if raw_scale else None
            elif upper_type == "FLOAT":
                # FLOAT(n): n decides single (<= 21) vs double precision.
                precision = int(raw_len) if raw_len else None
            # For integer/other float types length/precision/scale stay None

            # NOT NULL need not follow the type directly: DOUBLE PRECISION,
            # FOR BIT DATA, CCSID EBCDIC, ... may stand between them, and the
            # regex's optional group then simply matches nothing. Mask quoted
            # literals/identifiers and SQL comments so e.g. DEFAULT 'NOT NULL'
            # is not mistaken for an unquoted NOT NULL constraint.
            nullable = not (
                not_null_flag is not None
                or _SQL_NOT_NULL_RE.search(_mask_sql_quotes_and_comments(col_text))
            )

            self.columns.append(
                DB2ColumnDefinition(
                    name=col_name,
                    db2_type=db2_type,
                    length=length,
                    precision=precision,
                    scale=scale,
                    nullable=nullable,
                )
            )

    def set_sql_text(self, sql_text: str) -> None:
        """Override to also parse table name and column definitions."""
        # Reset state so re-invocations don't accumulate duplicates
        self.table_name = None
        self.columns = []
        super().set_sql_text(sql_text)
        # Extract table name
        m = _SQL_DECLARE_TABLE_RE.match(sql_text.lstrip())
        if m:
            self.table_name = _normalize_sql_table_name(m.group(1))
            if self.table_name not in self.tables:
                self.tables.append(self.table_name)
        # Parse columns
        self._parse_columns(sql_text)

    def get_structured_output(self) -> SQLStatementInfo:
        """Get structured output for DECLARE TABLE."""
        result = SQLStatementInfo()
        result.table = self.table_name
        result.query = self.sql_text
        return result

    def to_dict(self) -> dict[str, Any]:
        """Convert to dictionary representation."""
        result = super().to_dict()
        result.update(
            {
                "table_name": self.table_name,
                "columns": [c.to_dict() for c in self.columns],
            }
        )
        return result


class FetchStatement(ExecSQLStatement):
    """AST node specifically for FETCH statements."""

    def __init__(self, location: SourceLocation):
        super().__init__(location)
        self.statement_type = "FETCH"
        #: NEXT (the default), PRIOR, FIRST, LAST, CURRENT, BEFORE, AFTER,
        #: ABSOLUTE or RELATIVE.
        self.fetch_direction: str = "NEXT"
        self.fetch_count: int | None = None

    def set_fetch_direction(self, direction: str) -> None:
        """Set the fetch orientation (NEXT, PRIOR, FIRST, LAST, ...)."""
        self.fetch_direction = direction.upper()

    def get_structured_output(self) -> SQLStatementInfo:
        """Get structured output for FETCH."""
        result = SQLStatementInfo()
        if self.into_variables:
            result.cursor = f"FETCH :{','.join(self.into_variables)} FROM {self.cursor_name or 'UNKNOWN'}"
        else:
            result.cursor = f"FETCH FROM {self.cursor_name or 'UNKNOWN'}"
        return result

    def to_dict(self) -> dict[str, Any]:
        """Convert to dictionary representation."""
        result = super().to_dict()
        result.update(
            {"fetch_direction": self.fetch_direction, "fetch_count": self.fetch_count}
        )
        return result


class DynamicSQLStatement(ExecSQLStatement):
    """AST node for dynamic SQL (PREPARE/EXECUTE)."""

    def __init__(self, location: SourceLocation):
        super().__init__(location)
        self.statement_type = "DYNAMIC-SQL"
        self.dynamic_sql_text: str | None = None
        self.using_variables: list[str] = []

    def add_using_variable(self, variable: str) -> None:
        """Add a variable to the USING clause."""
        if variable not in self.using_variables:
            self.using_variables.append(variable)

    def to_dict(self) -> dict[str, Any]:
        """Convert to dictionary representation."""
        result = super().to_dict()
        result.update(
            {
                "dynamic_sql_text": self.dynamic_sql_text,
                "using_variables": self.using_variables,
            }
        )
        return result


class TransactionControlStatement(ExecSQLStatement):
    """AST node for transaction control statements (COMMIT, ROLLBACK)."""

    def __init__(self, location: SourceLocation):
        super().__init__(location)
        self.statement_type = "TRANSACTION-CONTROL"
        self.savepoint_name: str | None = None
        self.is_work: bool = False  # COMMIT WORK vs COMMIT

    def set_sql_text(self, sql: str) -> None:
        """Set the SQL text and detect WORK keyword."""
        super().set_sql_text(sql)
        upper_sql = sql.upper()
        if "WORK" in upper_sql:
            self.is_work = True
        # Auto-detect savepoint
        match = _SQL_SAVEPOINT_RE.search(sql)
        if match:
            self.savepoint_name = match.group(1)

    def set_savepoint(self, savepoint: str) -> None:
        """Set savepoint name for ROLLBACK TO SAVEPOINT."""
        self.savepoint_name = savepoint

    def get_structured_output(self) -> SQLStatementInfo:
        """Get structured output for transaction control."""
        result = SQLStatementInfo()
        result.query = self.sql_text
        return result

    def to_dict(self) -> dict[str, Any]:
        """Convert to dictionary representation."""
        result = super().to_dict()
        result.update({"savepoint_name": self.savepoint_name, "is_work": self.is_work})
        return result


def _build_declare_cursor(
    sql_text: str, location: SourceLocation
) -> DeclareCursorStatement:
    """Build a :class:`DeclareCursorStatement`, extracting the query and
    cursor options only after the matched ``DECLARE ... CURSOR`` header."""
    declare_stmt = DeclareCursorStatement(location)
    declare_stmt.set_sql_text(sql_text)
    header = _match_declare_cursor(sql_text)
    if header:
        declare_stmt.cursor_name, body_start = header
        tail = sql_text[body_start:]
    else:
        tail = sql_text.lstrip()
    masked_tail_offsets = _mask_sql_comments_preserve_offsets(tail)
    select_match = _SQL_FOR_SELECT_RE.search(masked_tail_offsets)
    if select_match:
        declare_stmt.set_select_statement(
            tail[select_match.start(1) : select_match.end(1)]
        )
    masked_tail = _mask_sql_quotes_and_comments(tail)
    if _SQL_WITH_HOLD_RE.search(masked_tail):
        declare_stmt.add_cursor_option("WITH HOLD")
    if _SQL_FOR_UPDATE_RE.search(masked_tail):
        declare_stmt.add_cursor_option("FOR UPDATE")
    return declare_stmt


def parse_exec_sql(sql_text: str, location: SourceLocation) -> ExecSQLStatement:
    """Factory function to parse EXEC SQL and return the appropriate statement type.

    Args:
        sql_text: The SQL text (without EXEC SQL and END-EXEC)
        location: Source location for the statement

    Returns:
        Appropriate ExecSQLStatement subclass based on the SQL type
    """
    normalized = " ".join(sql_text.strip().split())
    upper_sql = normalized.upper()

    # Determine statement type and create appropriate node
    if upper_sql.startswith("DECLARE"):
        if _match_declare_cursor(sql_text) is not None:
            return _build_declare_cursor(sql_text, location)

        if _SQL_DECLARE_TABLE_RE.match(upper_sql):
            # DCLGEN-generated DECLARE TABLE statement
            table_stmt = DeclareTableStatement(location)
            table_stmt.set_sql_text(sql_text)
            return table_stmt

    if upper_sql.startswith("FETCH"):
        fetch_stmt = FetchStatement(location)
        fetch_stmt.set_sql_text(sql_text)
        # Orientation and rowset size, read positionally: a substring test
        # took ``FETCH C1 INTO :WS-LAST-NAME`` for a FETCH LAST.
        direction, _cursor, rows = _parse_fetch_clause(sql_text)
        if direction:
            fetch_stmt.set_fetch_direction(direction)
        fetch_stmt.fetch_count = rows
        return fetch_stmt

    elif upper_sql.startswith("PREPARE") or upper_sql.startswith("EXECUTE"):
        dynamic_stmt = DynamicSQLStatement(location)
        dynamic_stmt.set_sql_text(sql_text)
        # Extract USING variables
        match = _SQL_USING_VARS_RE.search(sql_text)
        if match:
            using_clause = match.group(1)
            vars_matches = _SQL_HOST_VAR_RE.findall(using_clause)
            for var in vars_matches:
                dynamic_stmt.add_using_variable(var)
        return dynamic_stmt

    elif upper_sql.startswith("COMMIT") or upper_sql.startswith("ROLLBACK"):
        txn_stmt = TransactionControlStatement(location)
        txn_stmt.set_sql_text(sql_text)
        if "WORK" in upper_sql:
            txn_stmt.is_work = True
        # Check for savepoint
        match = _SQL_SAVEPOINT_RE.search(sql_text)
        if match:
            txn_stmt.set_savepoint(match.group(1))
        return txn_stmt

    else:
        # Default to generic ExecSQLStatement
        generic_stmt = ExecSQLStatement(location)
        generic_stmt.set_sql_text(sql_text)
        return generic_stmt


__all__ = [
    "DB2ColumnDefinition",
    "SQLStatementInfo",
    "SQLStatementType",
    "ExecSQLStatement",
    "DeclareCursorStatement",
    "DeclareTableStatement",
    "FetchStatement",
    "DynamicSQLStatement",
    "TransactionControlStatement",
    "db2_type_to_cobol_pic",
    "db2_type_to_cobol_usage",
    "parse_exec_sql",
]
