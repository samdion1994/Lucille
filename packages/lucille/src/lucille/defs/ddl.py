"""DB2 for z/OS data definitions: tables, columns, keys, indexes, views, aliases, comments.

``parse_ddl(source)`` reads the ``CREATE`` / ``ALTER`` / ``COMMENT ON`` /
``LABEL ON`` statements of a DDL member (SPUFI or DSNTEP2 input, or a plain
``.sql`` script). Statements it does not model (GRANT, INSERT, SET, ...) are
counted under ``ignored_statements`` rather than dropped silently.
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from typing import Any

from lucille.core.lines import split_source_lines

from ._cards import is_card_deck, overlong_records, strip_sequence_field

#: ``WITH DEFAULT`` / ``DEFAULT`` with no value: DB2 supplies the type's default.
SYSTEM_DEFAULT = "(type default)"


@dataclass
class DdlColumn:
    name: str
    data_type: str
    nullable: bool = True
    default: str | None = None
    comment: str | None = None
    label: str | None = None
    position: int = 0
    #: The default was written as a quoted string: ``DEFAULT 'NULL'`` is
    #: the text NULL, ``DEFAULT NULL`` is no value. `default` holds the
    #: text without its quotes either way.
    default_is_string: bool = False

    def to_dict(self) -> dict[str, Any]:
        return {
            "name": self.name,
            "type": self.data_type,
            "nullable": self.nullable,
            "default": self.default,
            "default_is_string": self.default_is_string,
            "comment": self.comment,
            "label": self.label,
            "position": self.position,
        }


@dataclass
class DdlTable:
    name: str
    line: int
    columns: list[DdlColumn] = field(default_factory=list)
    primary_key: list[str] = field(default_factory=list)
    unique_keys: list[list[str]] = field(default_factory=list)
    foreign_keys: list[dict[str, Any]] = field(default_factory=list)
    indexes: list[dict[str, Any]] = field(default_factory=list)
    tablespace: str | None = None
    like: str | None = None
    comment: str | None = None
    label: str | None = None
    name_parts: tuple[str, ...] = field(default=(), repr=False)

    def column(self, name: str) -> DdlColumn | None:
        for col in self.columns:
            if col.name == name:
                return col
        return None

    def _split_name(self) -> tuple[str | None, str]:
        if self.name_parts:
            if len(self.name_parts) == 1:
                return None, self.name_parts[0]
            return ".".join(self.name_parts[:-1]), self.name_parts[-1]
        schema, _, table = self.name.rpartition(".")
        return schema or None, table

    def to_dict(self) -> dict[str, Any]:
        schema, table = self._split_name()
        return {
            "name": self.name,
            "schema": schema,
            "table": table,
            "line": self.line,
            "columns": [c.to_dict() for c in self.columns],
            "primary_key": self.primary_key,
            "unique_keys": self.unique_keys,
            "foreign_keys": self.foreign_keys,
            "indexes": self.indexes,
            "tablespace": self.tablespace,
            "like": self.like,
            "comment": self.comment,
            "label": self.label,
        }


@dataclass
class DdlDefinitions:
    tables: list[DdlTable] = field(default_factory=list)
    views: list[dict[str, Any]] = field(default_factory=list)
    aliases: list[dict[str, Any]] = field(default_factory=list)
    indexes: list[dict[str, Any]] = field(default_factory=list)
    other_objects: list[dict[str, Any]] = field(default_factory=list)
    ignored_statements: dict[str, int] = field(default_factory=dict)
    warnings: list[dict[str, Any]] = field(default_factory=list)

    def table(self, name: str) -> DdlTable | None:
        for tbl in self.tables:
            if tbl.name == name:
                return tbl
        return None

    def to_dict(self) -> dict[str, Any]:
        return {
            "kind": "DDL",
            "tables": [t.to_dict() for t in self.tables],
            "views": self.views,
            "aliases": self.aliases,
            "indexes": self.indexes,
            "other_objects": self.other_objects,
            "ignored_statements": self.ignored_statements,
            "warnings": self.warnings,
        }


# ---------------------------------------------------------------------------
# Lexing
# ---------------------------------------------------------------------------

_TERMINATOR_DIRECTIVE = re.compile(r"^\s*--#SET\s+TERMINATOR\s+(\S)", re.IGNORECASE)
_TOKEN = re.compile(
    r"""
    (?P<string>'(?:[^']|'')*')
  | (?P<quoted>"(?:[^"]|"")*")
  | (?P<word>[A-Za-z0-9_@#$]+)
  | (?P<punct>[(),.=])
  | (?P<other>\S)
    """,
    re.VERBOSE,
)


@dataclass
class _Tok:
    text: str
    kind: str
    line: int
    #: 0-based column of the first character, and the (line, column) just
    #: past the last one; a string constant may end on a later line.
    column: int = 0
    end_line: int = 0
    end_column: int = 0

    @property
    def upper(self) -> str:
        return self.text.upper() if self.kind == "word" else self.text


def _closing_quote(text: str, start: int, quote: str) -> int:
    """The index of the quote that closes a literal at or after *start* in
    *text* (a doubled quote is an escaped one), or -1 when the line ends
    first."""
    position = start
    while True:
        found = text.find(quote, position)
        if found < 0:
            return -1
        if text.startswith(quote * 2, found):
            position = found + 2
            continue
        return found


#: A card image (a line with a sequence field, or padded to exactly 72 or
#: 80 columns): a string constant on it runs to column 72 and goes on in
#: column 1 of the next line, blanks included.
_CARD_WIDTHS = (72, 80)


@dataclass
class _OpenString:
    """A string constant that runs past the end of its line (#79)."""

    quote: str
    line: int
    column: int
    #: (text, the line is a full card) per line of the constant
    parts: list[tuple[str, bool]] = field(default_factory=list)

    def token(self, end_line: int, end_column: int) -> _Tok:
        """The whole literal, ending before (*end_line*, *end_column*). A piece from a full card image is joined to
        the next as it stands (DB2's continuation to column 72); a shorter
        line's piece is joined by one blank, without the blanks around the
        break."""
        kind = "string" if self.quote == "'" else "quoted"
        body = ""
        for index, (text, _full) in enumerate(self.parts):
            if index == 0:
                body = text
                continue
            if self.parts[index - 1][1]:
                body += text
            else:
                body = body.rstrip() + " " + text.lstrip()
        text = f"{self.quote}{body}{self.quote}"
        return _Tok(text, kind, self.line, self.column, end_line, end_column)


def _statements(
    source: str, warnings: list[dict[str, Any]] | None = None
) -> list[list[_Tok]]:
    """The token lists of every statement, split on the terminator outside
    quotes. A string constant may run over several lines (#79). A quote the
    member never closes is a stray: it is read as a plain character, so it
    cannot swallow the statements after it, with a warning in *warnings*."""
    stray: set[tuple[int, int]] = set()
    while True:
        statements, unclosed = _lex(source, stray)
        if unclosed is None:
            return statements
        stray.add(unclosed)
        if warnings is not None:
            warnings.append(
                {
                    "line": unclosed[0],
                    "message": "a quote is never closed (the member ends inside "
                    "the string): read as a plain character",
                }
            )


@dataclass
class _LexState:
    stray: set[tuple[int, int]]
    statements: list[list[_Tok]] = field(default_factory=list)
    current: list[_Tok] = field(default_factory=list)
    terminator: str = ";"
    in_block_comment: bool = False
    open_string: _OpenString | None = None


def _continue_open_string(
    state: _LexState, text: str, line_no: int, full: bool
) -> int | None:
    """Resume an open multi-line string on *text*; return next position or None."""
    open_string = state.open_string
    assert open_string is not None
    close = _closing_quote(text, 0, open_string.quote)
    if close < 0:
        open_string.parts.append((text, full))
        return None
    open_string.parts.append((text[:close], False))
    state.current.append(open_string.token(line_no, close + 1))
    state.open_string = None
    return close + 1


def _lex_token_at(
    state: _LexState, text: str, line_no: int, position: int, full: bool
) -> int | None:
    """Lex one non-comment, non-blank item at *position*; return next position or None."""
    quote = text[position]
    if quote == state.terminator:
        if state.current:
            state.statements.append(state.current)
        state.current = []
        return position + 1
    if (line_no, position) in state.stray:
        state.current.append(
            _Tok(quote, "other", line_no, position, line_no, position + 1)
        )
        return position + 1
    if quote in "'\"" and _closing_quote(text, position + 1, quote) < 0:
        state.open_string = _OpenString(quote, line_no, position)
        state.open_string.parts.append((text[position + 1 :], full))
        return None
    tok = _match_token(text, position, line_no, state.terminator)
    if tok is None:  # pragma: no cover - _TOKEN matches any non-blank character
        return position + 1
    state.current.append(tok)
    return tok.end_column


def _lex_line(
    state: _LexState, text: str, line_no: int, position: int, full: bool
) -> None:
    """Scan tokens from *text* starting at *position* into *state*."""
    while position < len(text):
        if state.in_block_comment:
            end = text.find("*/", position)
            if end < 0:
                return
            state.in_block_comment = False
            position = end + 2
            continue
        if text.startswith("--", position):
            return
        if text.startswith("/*", position):
            state.in_block_comment = True
            position += 2
            continue
        if text[position].isspace():
            position += 1
            continue
        next_pos = _lex_token_at(state, text, line_no, position, full)
        if next_pos is None:
            return
        position = next_pos


def _lex(
    source: str, stray: set[tuple[int, int]]
) -> tuple[list[list[_Tok]], tuple[int, int] | None]:
    """The statements of *source*, reading a quote at a (line, column) in
    *stray* as a plain character; plus the position of a quote whose string
    runs to the end of the member, or None."""
    state = _LexState(stray=stray)
    lines = split_source_lines(source)
    deck = is_card_deck(lines)
    for line_no, raw in enumerate(lines, start=1):
        if state.open_string is None and not state.in_block_comment:
            directive = _TERMINATOR_DIRECTIVE.match(raw)
            if directive:
                state.terminator = directive.group(1)
                continue
        text, sequenced = strip_sequence_field(raw, deck)
        full = sequenced or len(raw) in _CARD_WIDTHS
        position = 0
        if state.open_string is not None:
            resumed = _continue_open_string(state, text, line_no, full)
            if resumed is None:
                continue
            position = resumed
        _lex_line(state, text, line_no, position, full)
    if state.open_string is not None:
        return state.statements, (state.open_string.line, state.open_string.column)
    if state.current:
        state.statements.append(state.current)
    return state.statements, None


def _match_token(
    text: str, position: int, line_no: int, terminator: str
) -> _Tok | None:
    """Match the next token at *position*, stopping a word before *terminator*."""
    token = _TOKEN.match(text, position)
    if token is None:  # pragma: no cover - _TOKEN matches any non-blank character
        return None
    kind = token.lastgroup or "other"
    matched = token.group(0)
    end = token.end()
    if kind == "word" and terminator in matched:
        cut = matched.find(terminator)
        matched = matched[:cut]
        end = position + cut
    return _Tok(matched, kind, line_no, position, line_no, end)


def _name_text(tok: _Tok) -> str:
    if tok.kind == "quoted":
        return tok.text[1:-1].replace('""', '"')
    return tok.text.upper()


def _string_text(tok: _Tok) -> str:
    return tok.text[1:-1].replace("''", "'") if tok.kind == "string" else tok.text


class _Cursor:
    def __init__(self, tokens: list[_Tok]) -> None:
        self.tokens = tokens
        self.index = 0

    def peek(self, offset: int = 0) -> _Tok | None:
        position = self.index + offset
        return self.tokens[position] if position < len(self.tokens) else None

    def peek_upper(self, offset: int = 0) -> str:
        tok = self.peek(offset)
        return tok.upper if tok else ""

    def next(self) -> _Tok | None:
        tok = self.peek()
        if tok is not None:
            self.index += 1
        return tok

    def accept(self, *words: str) -> bool:
        if self.peek_upper() in words:
            self.index += 1
            return True
        return False

    def qualified_parts(self) -> list[str]:
        """``A.B.C`` -> ``["A", "B", "C"]`` (unquoted parts upper-cased;
        quoted identifiers keep their case and any embedded dots intact)."""
        tok = self.next()
        if tok is None or tok.kind not in ("word", "quoted"):
            return []
        parts = [_name_text(tok)]
        while self.peek_upper() == "." and self.peek(1) is not None:
            nxt = self.peek(1)
            if nxt is None or nxt.kind not in ("word", "quoted"):
                break
            self.index += 2
            parts.append(_name_text(nxt))
        return parts

    def qualified_name(self) -> str | None:
        """``A.B.C`` -> ``A.B.C`` (unquoted parts upper-cased)."""
        parts = self.qualified_parts()
        return ".".join(parts) if parts else None

    def paren_group(self) -> list[_Tok]:
        """The tokens inside the parenthesised group at the cursor (cursor moves past it)."""
        if self.peek_upper() != "(":
            return []
        self.index += 1
        depth = 1
        inner: list[_Tok] = []
        while (tok := self.next()) is not None:
            if tok.text == "(":
                depth += 1
            elif tok.text == ")":
                depth -= 1
                if depth == 0:
                    break
            inner.append(tok)
        return inner


def _split_commas(tokens: list[_Tok]) -> list[list[_Tok]]:
    parts: list[list[_Tok]] = [[]]
    depth = 0
    for tok in tokens:
        if tok.text == "(":
            depth += 1
        elif tok.text == ")":
            depth -= 1
        elif tok.text == "," and depth == 0:
            parts.append([])
            continue
        parts[-1].append(tok)
    return [p for p in parts if p]


def _column_names(tokens: list[_Tok]) -> list[str]:
    """Names of a column list ``(A ASC, B DESC)`` (order keywords dropped)."""
    names = []
    for part in _split_commas(tokens):
        if part and part[0].kind in ("word", "quoted"):
            names.append(_name_text(part[0]))
    return names


def _join(tokens: list[_Tok]) -> str:
    out = ""
    for tok in tokens:
        text = tok.upper if tok.kind == "word" else tok.text
        if out and not (text in "(),." or out.endswith("(") or out.endswith(".")):
            out += " "
        out += text
    return out


# ---------------------------------------------------------------------------
# Statements
# ---------------------------------------------------------------------------

_COLUMN_STOP = frozenset(
    {
        "NOT",
        "NULL",
        "DEFAULT",
        "PRIMARY",
        "UNIQUE",
        "REFERENCES",
        "GENERATED",
        "CONSTRAINT",
        "CHECK",
        "AS",
        "IMPLICITLY",
        "INLINE",
        "FIELDPROC",
    }
)


def _column(
    part: list[_Tok], position: int
) -> tuple[DdlColumn, dict[str, Any] | None, bool, bool]:
    """A column definition: the column, an inline foreign key, and whether it is
    the primary key and whether it is declared UNIQUE."""
    name = _name_text(part[0])
    type_tokens: list[_Tok] = []
    index = 1
    while index < len(part):
        tok = part[index]
        word = tok.upper
        if word in _COLUMN_STOP:
            break
        if (
            word == "WITH"
            and index + 1 < len(part)
            and part[index + 1].upper == "DEFAULT"
        ):
            break
        type_tokens.append(tok)
        index += 1
    column = DdlColumn(name=name, data_type=_join(type_tokens), position=position)
    foreign_key: dict[str, Any] | None = None
    primary = False
    unique = False
    rest = part[index:]
    words = _top_level_words(rest)
    if _implicitly_not_null(column.data_type, words):
        column.nullable = False
    for offset, word in enumerate(words):
        if word == "NOT" and offset + 1 < len(words) and words[offset + 1] == "NULL":
            column.nullable = False
        elif word == "PRIMARY":
            primary = True
            column.nullable = False
        elif word == "UNIQUE":
            unique = True
        elif word == "DEFAULT":
            if offset >= 2 and words[offset - 2 : offset] == ["GENERATED", "BY"]:
                continue
            column.default, column.default_is_string = _default_value(
                rest[offset + 1 :]
            )
        elif word == "REFERENCES" and offset + 1 < len(rest):
            cursor = _Cursor(rest[offset + 1 :])
            target = cursor.qualified_name()
            foreign_key = {
                "columns": [name],
                "references": target,
                "referenced_columns": _column_names(cursor.paren_group()),
                "name": None,
                "on_delete": _on_delete(cursor),
            }
    return column, foreign_key, primary, unique


def _top_level_words(tokens: list[_Tok]) -> list[str]:
    """The upper-cased text of *tokens*, with every token inside parentheses
    blanked out, so that ``CHECK (B IS NOT NULL)`` or the options of ``AS
    IDENTITY (...)`` are not read as the column's own clauses. The list keeps
    one entry per token, so an offset in it is an offset in *tokens*."""
    words: list[str] = []
    depth = 0
    for tok in tokens:
        if tok.text == "(":
            depth += 1
        elif tok.text == ")":
            depth = max(depth - 1, 0)
        words.append(tok.upper if depth == 0 and tok.text != ")" else "")
    return words


def _implicitly_not_null(data_type: str, words: list[str]) -> bool:
    """True for the columns DB2 makes NOT NULL without the words NOT NULL: a
    ROWID column, an identity column (``GENERATED ... AS IDENTITY``) and a
    row change timestamp (``... AS ROW CHANGE TIMESTAMP``)."""
    if data_type.split("(", 1)[0].strip() == "ROWID":
        return True
    for offset, word in enumerate(words[:-1]):
        if word != "AS":
            continue
        if words[offset + 1] == "IDENTITY" and "GENERATED" in words[:offset]:
            return True
        if words[offset + 1 : offset + 4] == ["ROW", "CHANGE", "TIMESTAMP"]:
            return True
    return False


_ALTER_ACTION_KEYWORDS = frozenset({"ADD", "ALTER", "DROP", "RENAME"})
_ALTER_CLAUSE_STOP = _ALTER_ACTION_KEYWORDS | {","}


def _default_value(tokens: list[_Tok]) -> tuple[str, bool]:
    """The value after DEFAULT (``NULL``, a constant, or the type's default)
    and whether it was a quoted string."""
    if tokens and tokens[0].kind != "string" and tokens[0].upper == "NULL":
        return "NULL", False
    value: list[_Tok] = []
    depth = 0
    for nxt in tokens:
        if depth == 0 and (
            nxt.upper in _COLUMN_STOP or nxt.upper in _ALTER_CLAUSE_STOP
        ):
            break
        if nxt.text == "(":
            depth += 1
        elif nxt.text == ")" and depth > 0:
            depth -= 1
        value.append(nxt)
    if not value:
        return SYSTEM_DEFAULT, False
    if len(value) == 1:
        return _string_text(value[0]), value[0].kind == "string"
    if len(value) == 2 and value[0].text in ("-", "+"):
        return value[0].text + _string_text(value[1]), False
    return _source_text(value), False


def _source_text(tokens: list[_Tok]) -> str:
    """*tokens* as the source writes them: tokens that touch are joined as
    they stand (``-1.50``, ``X'0000'``, ``1.5E-3``), others with one blank;
    a leading sign always touches what follows. Words are upper-cased."""
    out = ""
    previous: _Tok | None = None
    for tok in tokens:
        text = tok.upper if tok.kind == "word" else tok.text
        if previous is not None and out not in ("-", "+"):
            touching = (
                previous.end_line == tok.line and previous.end_column == tok.column
            )
            if not touching:
                out += " "
        out += text
        previous = tok
    return out


_DELETE_RULE_WORDS = frozenset({"CASCADE", "RESTRICT", "NO", "ACTION", "SET", "NULL"})


def _on_delete(cursor: _Cursor) -> str | None:
    """The ``ON DELETE`` rule (``CASCADE``, ``SET NULL``, ...) from *cursor* on."""
    while cursor.peek() is not None:
        if cursor.accept("ON") and cursor.accept("DELETE"):
            rule: list[str] = []
            while cursor.peek_upper() in _DELETE_RULE_WORDS:
                cursor.next()
                rule.append(cursor.tokens[cursor.index - 1].upper)
            return " ".join(rule) or None
        cursor.next()
    return None


def _is_constraint_body(tokens: list[_Tok]) -> bool:
    """True when *tokens* start a table-level constraint clause (after optional
    ``CONSTRAINT <name>``)."""
    if len(tokens) < 2 or tokens[0].kind != "word":
        return False
    head = tokens[0].upper
    nxt = tokens[1]
    if head in ("CHECK", "UNIQUE"):
        return nxt.text == "("
    if head == "PRIMARY":
        return (
            nxt.kind == "word"
            and nxt.upper == "KEY"
            and len(tokens) >= 3
            and tokens[2].text == "("
        )
    if head == "FOREIGN":
        return nxt.kind == "word" and nxt.upper == "KEY"
    return False


def _is_table_constraint(part: list[_Tok]) -> bool:
    """True when *part* is a table-level constraint rather than a column named
    ``CHECK``, ``UNIQUE``, ``PRIMARY``, ``FOREIGN``, or ``CONSTRAINT``."""
    if not part or part[0].kind != "word":
        return False
    if part[0].upper == "CONSTRAINT":
        return (
            len(part) >= 4
            and part[1].kind in ("word", "quoted")
            and _is_constraint_body(part[2:])
        )
    return _is_constraint_body(part)


def _constraint(part: list[_Tok], table: DdlTable) -> bool:
    """Apply a table constraint; False when *part* is not one."""
    cursor = _Cursor(part)
    name: str | None = None
    if cursor.accept("CONSTRAINT"):
        tok = cursor.next()
        name = _name_text(tok) if tok else None
    if cursor.accept("PRIMARY"):
        cursor.accept("KEY")
        table.primary_key = _column_names(cursor.paren_group())
        for col_name in table.primary_key:
            col = table.column(col_name)
            if col is not None:
                col.nullable = False
        return True
    if cursor.accept("UNIQUE"):
        table.unique_keys.append(_column_names(cursor.paren_group()))
        return True
    if cursor.accept("FOREIGN"):
        cursor.accept("KEY")
        if cursor.peek_upper() != "(":
            tok = cursor.next()
            name = name or (_name_text(tok) if tok else None)
        columns = _column_names(cursor.paren_group())
        target = None
        referenced: list[str] = []
        if cursor.accept("REFERENCES"):
            target = cursor.qualified_name()
            referenced = _column_names(cursor.paren_group())
        on_delete = _on_delete(cursor)
        table.foreign_keys.append(
            {
                "name": name,
                "columns": columns,
                "references": target,
                "referenced_columns": referenced,
                "on_delete": on_delete,
            }
        )
        return True
    if cursor.accept("CHECK"):
        return True
    return name is not None


class _DdlBuilder:
    def __init__(self) -> None:
        self.result = DdlDefinitions()

    def ignore(self, words: list[str]) -> None:
        if words[:3] == ["CREATE", "OR", "REPLACE"] and len(words) >= 4:
            key = f"CREATE {words[3]}"
        elif words[:1] in (["CREATE"], ["DROP"], ["ALTER"]):
            key = " ".join(words[:2])
        else:
            key = words[0]
        self.result.ignored_statements[key] = (
            self.result.ignored_statements.get(key, 0) + 1
        )

    def warn(self, line: int, message: str) -> None:
        self.result.warnings.append({"line": line, "message": message})

    def statement(self, tokens: list[_Tok]) -> None:
        cursor = _Cursor(tokens)
        words = [t.upper for t in tokens[:4]]
        if cursor.accept("CREATE"):
            if cursor.accept("OR"):
                cursor.accept("REPLACE")
            self.create(cursor, tokens[0].line, words)
        elif cursor.accept("ALTER") and cursor.accept("TABLE"):
            self.alter_table(cursor, tokens[0].line)
        elif (
            cursor.peek_upper() in ("COMMENT", "LABEL") and cursor.peek_upper(1) == "ON"
        ):
            kind = cursor.next()
            cursor.next()
            self.comment(
                cursor, "comment" if kind and kind.upper == "COMMENT" else "label"
            )
        else:
            self.ignore(words)

    def create(self, cursor: _Cursor, line: int, words: list[str]) -> None:
        unique = cursor.accept("UNIQUE")
        if unique and cursor.accept("WHERE"):
            cursor.accept("NOT")
            cursor.accept("NULL")
        cursor.accept("GLOBAL", "AUXILIARY", "LOB", "PUBLIC")
        cursor.accept("TEMPORARY")
        kind = cursor.next()
        kind_word = kind.upper if kind else ""
        if kind_word == "TABLE":
            self.create_table(cursor, line)
        elif kind_word == "INDEX":
            self.create_index(cursor, line, unique)
        elif kind_word == "VIEW":
            self.create_view(cursor, line)
        elif kind_word in ("ALIAS", "SYNONYM"):
            self.create_alias(cursor, kind_word, line)
        elif kind_word in (
            "TABLESPACE",
            "DATABASE",
            "STOGROUP",
            "SEQUENCE",
            "PROCEDURE",
        ):
            name = cursor.qualified_name()
            database = cursor.qualified_name() if cursor.accept("IN") else None
            self.result.other_objects.append(
                {"kind": kind_word, "name": name, "database": database, "line": line}
            )
        else:
            self.ignore(words)

    def create_alias(self, cursor: _Cursor, kind_word: str, line: int) -> None:
        name = cursor.qualified_name()
        target: str | None = None
        if cursor.accept("FOR"):
            nxt = cursor.peek(1)
            if (
                cursor.peek_upper() in ("TABLE", "SEQUENCE", "MODULE")
                and nxt is not None
                and nxt.kind in ("word", "quoted")
            ):
                cursor.next()
            target = cursor.qualified_name()
        self.result.aliases.append(
            {"name": name, "kind": kind_word, "target": target, "line": line}
        )

    def create_table(self, cursor: _Cursor, line: int) -> None:
        parts = cursor.qualified_parts()
        if not parts:
            self.warn(line, "CREATE TABLE without a name")
            return
        table = DdlTable(name=".".join(parts), line=line, name_parts=tuple(parts))
        if cursor.accept("LIKE"):
            table.like = cursor.qualified_name()
        else:
            for part in _split_commas(cursor.paren_group()):
                self.table_element(table, part)
        while cursor.peek() is not None:
            if cursor.peek_upper() == "(":
                cursor.paren_group()
                continue
            if cursor.accept("IN"):
                if cursor.accept("DATABASE"):
                    cursor.qualified_name()
                elif cursor.peek_upper() != "(":
                    ts = cursor.qualified_name()
                    if ts is not None:
                        table.tablespace = ts
                continue
            cursor.next()
        self.result.tables.append(table)

    def table_element(self, table: DdlTable, part: list[_Tok]) -> None:
        if _is_table_constraint(part):
            _constraint(part, table)
            return
        column, foreign_key, primary, unique = _column(part, len(table.columns) + 1)
        table.columns.append(column)
        if foreign_key:
            table.foreign_keys.append(foreign_key)
        if primary:
            table.primary_key = [column.name]
        elif unique:
            table.unique_keys.append([column.name])

    def create_index(self, cursor: _Cursor, line: int, unique: bool) -> None:
        name = cursor.qualified_name()
        table_parts = cursor.qualified_parts() if cursor.accept("ON") else []
        table_name = ".".join(table_parts) if table_parts else None
        columns = _column_names(cursor.paren_group())
        tail = cursor.tokens[cursor.index :]
        clustered = _is_clustered(tail)
        index = {
            "name": name,
            "table": table_name,
            "columns": columns,
            "unique": unique,
            "cluster": clustered,
            "line": line,
        }
        self.result.indexes.append(index)
        table = self._find_table(table_parts)
        if table is not None:
            table.indexes.append({k: v for k, v in index.items() if k != "table"})

    def create_view(self, cursor: _Cursor, line: int) -> None:
        name = cursor.qualified_name()
        columns = _column_names(cursor.paren_group())
        cursor.accept("AS")
        body = cursor.tokens[cursor.index :]
        self.result.views.append(
            {
                "name": name,
                "columns": columns,
                "base_tables": _from_tables(body),
                "line": line,
            }
        )

    @staticmethod
    def _collect_alter_add_clause(cursor: _Cursor) -> list[_Tok]:
        """Collect tokens for one ``ALTER TABLE ... ADD`` clause up to ``,`` or next action."""
        remainder: list[_Tok] = []
        depth = 0
        while cursor.peek() is not None:
            word = cursor.peek_upper()
            if depth == 0 and remainder and word in _ALTER_CLAUSE_STOP:
                break
            tok = cursor.next()
            if tok is None:
                break
            if tok.text == "(":
                depth += 1
            elif tok.text == ")" and depth > 0:
                depth -= 1
            remainder.append(tok)
        return remainder

    def _apply_alter_add(
        self, table: DdlTable, remainder: list[_Tok], explicit_column: bool
    ) -> None:
        if (
            not explicit_column
            and len(remainder) >= 2
            and remainder[0].text == "("
            and remainder[-1].text == ")"
        ):
            for part in _split_commas(remainder[1:-1]):
                self.table_element(table, part)
            return
        if not explicit_column and _is_non_column_alter_add(remainder):
            return
        self.table_element(table, remainder)

    def alter_table(self, cursor: _Cursor, line: int) -> None:
        parts = cursor.qualified_parts()
        name = ".".join(parts) if parts else None
        table = self._find_table(parts)
        if table is None:
            self.warn(line, f"ALTER TABLE {name}, which this member does not create")
            return
        while (tok := cursor.peek()) is not None:
            if tok.kind == "word" and tok.upper == "ADD":
                cursor.next()
                explicit_column = cursor.accept("COLUMN")
                remainder = self._collect_alter_add_clause(cursor)
                if remainder:
                    self._apply_alter_add(table, remainder, explicit_column)
            elif tok.kind == "word" and tok.upper in _ALTER_ACTION_KEYWORDS:
                cursor.next()
                _skip_alter_action(cursor, tok.upper)
            else:
                cursor.next()

    def comment(self, cursor: _Cursor, attr: str) -> None:
        target_kind = cursor.peek_upper()
        if target_kind in ("TABLE", "COLUMN", "ALIAS", "INDEX", "VIEW"):
            cursor.next()
            parts = cursor.qualified_parts()
            if target_kind == "TABLE" and cursor.peek_upper() == "(":
                self._column_comments(parts, cursor, attr)
                return
            text = self.is_text(cursor)
            if target_kind == "COLUMN":
                if len(parts) >= 2:
                    self.set_column_text(parts[:-1], parts[-1], attr, text)
            elif target_kind == "TABLE":
                table = self._find_table(parts)
                if table is not None:
                    setattr(table, attr, text)
            return
        # COMMENT ON tbl (col IS 'x', col2 IS 'y')
        parts = cursor.qualified_parts()
        self._column_comments(parts, cursor, attr)

    def _column_comments(
        self, table_parts: list[str], cursor: _Cursor, attr: str
    ) -> None:
        for part in _split_commas(cursor.paren_group()):
            sub = _Cursor(part)
            column_name = sub.qualified_name() or ""
            self.set_column_text(table_parts, column_name, attr, self.is_text(sub))

    @staticmethod
    def is_text(cursor: _Cursor) -> str | None:
        cursor.accept("TEXT")
        cursor.accept("IS")
        tok = cursor.next()
        return _string_text(tok) if tok and tok.kind == "string" else None

    def _find_table(self, parts: list[str]) -> DdlTable | None:
        if not parts:
            return None
        target = tuple(parts)
        for tbl in self.result.tables:
            if tbl.name_parts:
                if tbl.name_parts == target:
                    return tbl
            elif tbl.name == ".".join(parts):
                return tbl
        return None

    def set_column_text(
        self, table_parts: list[str], column_name: str, attr: str, text: str | None
    ) -> None:
        table = self._find_table(table_parts)
        column = table.column(column_name) if table else None
        if column is not None:
            setattr(column, attr, text)


#: DB2 ``ALTER TABLE ... ADD`` table-option keywords that are not column names.
_NON_COLUMN_ALTER_ADD = frozenset(
    {
        "RESTRICT",
        "PARTITION",
        "PARTITIONING",
        "VERSIONING",
        "PERIOD",
        "MATERIALIZED",
        "ORGANIZE",
        "CLONE",
        "VALIDPROC",
        "EDITPROC",
        "FIELDPROC",
        "AUDIT",
        "VOLATILE",
        "APPEND",
        "SECURITY",
        "ROTATE",
    }
)

_NON_COLUMN_ALTER_ADD_PAIRS = frozenset(
    {
        ("DATA", "CAPTURE"),
        ("KEY", "LABEL"),
        ("NOT", "VOLATILE"),
        ("SYSTEM", "VERSIONING"),
    }
)


def _is_non_column_alter_add(tokens: list[_Tok]) -> bool:
    """Return True when an ``ALTER TABLE ... ADD`` clause is a table option, not a column."""
    first = tokens[0]
    if first.kind != "word":
        return False
    if first.upper in _NON_COLUMN_ALTER_ADD:
        return True
    if len(tokens) >= 2 and tokens[1].kind == "word":
        return (first.upper, tokens[1].upper) in _NON_COLUMN_ALTER_ADD_PAIRS
    return False


_DROP_OBJECT_KINDS = frozenset(
    {"COLUMN", "CONSTRAINT", "UNIQUE", "CHECK", "PERIOD", "PARTITION"}
)


def _consume_alter_action_target(cursor: _Cursor, action: str) -> None:
    """Consume optional object-kind keywords and target name(s) of an ALTER/DROP/RENAME action."""
    if action in ("ALTER", "RENAME"):
        cursor.accept("COLUMN", "PARTITION")
        cursor.next()
        if action == "RENAME" and cursor.accept("TO"):
            cursor.next()
        return
    if action == "DROP":
        if cursor.accept("PRIMARY", "FOREIGN"):
            cursor.accept("KEY")
        else:
            cursor.accept(*_DROP_OBJECT_KINDS)
        if cursor.peek_upper() not in ("", ","):
            cursor.next()


def _skip_alter_action(cursor: _Cursor, action: str) -> None:
    """Skip a non-ADD ``ALTER TABLE`` action up to the next top-level action or ``,``."""
    _consume_alter_action_target(cursor, action)
    depth = 0
    while (tok := cursor.peek()) is not None:
        if depth == 0 and tok.kind == "word" and tok.upper in _ALTER_ACTION_KEYWORDS:
            break
        if depth == 0 and tok.text == ",":
            cursor.next()
            break
        cursor.next()
        if tok.text == "(":
            depth += 1
        elif tok.text == ")" and depth > 0:
            depth -= 1


_FROM_STOP = frozenset(
    {
        "WHERE",
        "GROUP",
        "ORDER",
        "HAVING",
        "UNION",
        "EXCEPT",
        "INTERSECT",
        "FETCH",
        "WITH",
        "ON",
        "FOR",
        "OPTIMIZE",
    }
)
_JOIN_WORDS = frozenset({"JOIN", "INNER", "LEFT", "RIGHT", "FULL", "OUTER", "CROSS"})


def _is_clustered(tokens: list[_Tok]) -> bool:
    """True when *tokens* contain ``CLUSTER`` without a preceding ``NOT``."""
    return any(
        tok.upper == "CLUSTER" and (i == 0 or tokens[i - 1].upper != "NOT")
        for i, tok in enumerate(tokens)
    )


def _from_tables(tokens: list[_Tok]) -> list[str]:
    """Tables named after FROM and JOIN in a view's SELECT (nested selects included).

    A ``FROM`` inside a function call (``EXTRACT(YEAR FROM D)``,
    ``SUBSTR(X FROM 1)``, ``TRIM(... FROM X)``) is not a FROM clause, a table
    function (``TABLE(F(1))``) names no table, and the view's own common table
    expressions (``WITH CTE AS (...)``) are not base tables.
    """
    tables: list[str] = []
    expecting = False
    index = 0
    while index < len(tokens):
        tok = tokens[index]
        word = tok.upper
        if word == "FROM" and _is_from_clause(tokens, index):
            expecting = True
        elif word == "JOIN":
            expecting = True
        elif word == "," and expecting is False and _in_from_list(tokens, index):
            expecting = True
        elif expecting and tok.kind in ("word", "quoted") and word not in _JOIN_WORDS:
            if tok.kind == "word" and word in ("SELECT", "VALUES", "WITH"):
                expecting = False
            elif word in ("TABLE", "LATERAL") and _next_upper(tokens, index) == "(":
                expecting = False
            else:
                cursor = _Cursor(tokens[index:])
                name = cursor.qualified_name()
                if name and name not in tables:
                    tables.append(name)
                index += cursor.index
                expecting = False
                continue
        elif word in _FROM_STOP:
            expecting = False
        index += 1
    common = set(_common_table_names(tokens))
    return [name for name in tables if name not in common]


def _next_upper(tokens: list[_Tok], index: int) -> str:
    return tokens[index + 1].upper if index + 1 < len(tokens) else ""


def _is_from_clause(tokens: list[_Tok], index: int) -> bool:
    """True when the FROM at *index* follows a SELECT at the same depth.

    A FROM that only has an unmatched ``(`` before it (the argument list of
    ``EXTRACT``, ``SUBSTR``, ``TRIM``, ...) is a function's keyword.
    """
    depth = 0
    for back in range(index - 1, -1, -1):
        text = tokens[back].upper
        if text == ")":
            depth += 1
        elif text == "(":
            if depth == 0:
                return False
            depth -= 1
        elif depth == 0 and text == "SELECT":
            return True
    return False


def _cte_clause_names(cursor: _Cursor) -> list[str]:
    """Names defined by a ``WITH [RECURSIVE] name [(cols)] AS (...) [, ...]`` clause."""
    if not cursor.accept("WITH"):
        return []
    cursor.accept("RECURSIVE")
    names: list[str] = []
    while True:
        name = cursor.qualified_name()
        if name is None:
            return names
        if cursor.peek_upper() == "(":
            cursor.paren_group()
        if not cursor.accept("AS") or cursor.peek_upper() != "(":
            return names
        names.append(name)
        cursor.paren_group()
        if not cursor.accept(","):
            return names


def _common_table_names(tokens: list[_Tok]) -> list[str]:
    """Every CTE name defined at top level or inside subqueries."""
    names: list[str] = []
    for index, tok in enumerate(tokens):
        if tok.kind == "word" and tok.upper == "WITH":
            names.extend(_cte_clause_names(_Cursor(tokens[index:])))
    return names


_FROM_LIST_STOP = _FROM_STOP - {"ON"}


def _in_from_list(tokens: list[_Tok], index: int) -> bool:
    """True when the comma at *index* separates FROM-list entries (same depth as a FROM)."""
    depth = 0
    for back in range(index - 1, -1, -1):
        text = tokens[back].upper
        if text == ")":
            depth += 1
        elif text == "(":
            if depth == 0:
                return False
            depth -= 1
        elif depth == 0 and text == "FROM":
            return True
        elif depth == 0 and (text in _FROM_LIST_STOP or text == "SELECT"):
            return False
    return False


def parse_ddl(source: str) -> DdlDefinitions:
    """The tables, views, indexes and aliases a DDL member defines."""
    builder = _DdlBuilder()
    builder.result.warnings.extend(overlong_records(split_source_lines(source)))
    for tokens in _statements(source, builder.result.warnings):
        builder.statement(tokens)
    return builder.result
