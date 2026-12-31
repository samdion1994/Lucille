"""Narrow DECLARE scan: local entry names declared with an external alias."""

from ...lexer import Token, TokenType
from .call_parser import KEYWORD_TYPES

#: Keywords that open a DECLARE statement.
DECLARE_KEYWORDS = frozenset({"DCL", "DECLARE"})
#: PL/I has no reserved words: any keyword token can also be a declared name.
_NAME_TYPES = KEYWORD_TYPES | {TokenType.IDENTIFIER}


def scan_entry_aliases(tokens: list[Token], pos: int) -> dict[str, str]:
    """Return ``{local name: external name}`` for the DECLARE at *pos*.

    *pos* is the ``DCL``/``DECLARE`` token. Reads every comma-separated item,
    factored lists included: ``name ... ENTRY ...`` (for example
    ``DCL (A EXT('REAL_A'), B EXT('REAL_B')) ENTRY;``). With ``EXTERNAL('x')``
    (``EXT`` too, attributes in any order) the value is ``X``; without an
    alias it is the name itself, which marks a plain declaration that shadows
    an outer alias. Level-numbered structures and data that is not an ENTRY
    contribute nothing.
    """
    return {
        name: decl.external_name or name
        for name, decl in scan_entry_declarations(tokens, pos).items()
        if decl.entry
    }


def _is_external(tok: Token) -> bool:
    return tok.type == TokenType.EXTERNAL or (
        tok.type == TokenType.IDENTIFIER and tok.value.upper() == "EXT"
    )


def _string_argument(item: list[Token], k: int) -> str | None:
    """Return the string in ``( 'x' )`` starting at ``item[k]``, upper-cased."""
    if (
        k + 2 < len(item)
        and item[k].type == TokenType.LPAREN
        and item[k + 1].type == TokenType.STRING_LITERAL
        and item[k + 2].type == TokenType.RPAREN
    ):
        return item[k + 1].value.strip().upper() or None
    return None


def scan_generic_members(tokens: list[Token], pos: int) -> dict[str, list[str]]:
    """Return ``{generic name: [member, ...]}`` for the DECLARE at *pos*.

    Reads ``name GENERIC (member WHEN (...), member OTHERWISE, ...)``, once
    per comma-separated item. A generic name is only an alias the compiler
    resolves to one member from the argument types.
    """
    generics: dict[str, list[str]] = {}
    item: list[Token] = []
    depth = 0
    pos += 1
    while pos < len(tokens):
        tok = tokens[pos]
        if tok.type in (TokenType.SEMICOLON, TokenType.EOF):
            break
        if tok.type == TokenType.LPAREN:
            depth += 1
        elif tok.type == TokenType.RPAREN:
            depth -= 1
        if tok.type == TokenType.COMMA and depth == 0:
            _read_generic(item, generics)
            item = []
        else:
            item.append(tok)
        pos += 1
    _read_generic(item, generics)
    return generics


def _find_generic_lparen(item: list[Token]) -> int | None:
    """Return index of ``(`` after top-level ``GENERIC`` in ``item[1:]``, or None."""
    depth = 0
    for k in range(1, len(item) - 1):
        tok = item[k]
        if tok.type == TokenType.LPAREN:
            depth += 1
        elif tok.type == TokenType.RPAREN:
            depth = max(0, depth - 1)
        elif (
            depth == 0
            and tok.type == TokenType.IDENTIFIER
            and tok.value.upper() == "GENERIC"
            and item[k + 1].type == TokenType.LPAREN
        ):
            return k + 1
    return None


def _read_generic(item: list[Token], generics: dict[str, list[str]]) -> None:
    if len(item) < 3 or item[0].type not in _NAME_TYPES:
        return
    lparen = _find_generic_lparen(item)
    if lparen is None:
        return
    members: list[str] = []
    depth = 0
    expect_member = True
    for tok in item[lparen + 1 :]:
        if tok.type == TokenType.LPAREN:
            depth += 1
            continue
        if tok.type == TokenType.RPAREN:
            if depth == 0:
                break
            depth -= 1
            continue
        if depth:
            continue
        if tok.type == TokenType.COMMA:
            expect_member = True
        elif expect_member and tok.type in _NAME_TYPES:
            members.append(tok.value.upper())
            expect_member = False
    if members:
        generics[item[0].value.upper()] = members


class EntryDecl:
    """What one DECLARE says about a name's entry-ness (issues #36-#42)."""

    __slots__ = (
        "entry",
        "external",
        "external_name",
        "variable",
        "dimensioned",
        "builtin",
        "returns",
        "init",
        "param",
    )

    def __init__(self) -> None:
        #: Declared with the ENTRY attribute.
        self.entry = False
        #: Declared EXTERNAL / EXT (with or without a name argument).
        self.external = False
        #: The ``EXTERNAL('x')`` name, upper-cased.
        self.external_name: str | None = None
        #: ENTRY VARIABLE or ENTRY BASED(...): holds an entry, is none.
        self.variable = False
        #: Dimensioned ENTRY array (``DCL ARR(5) ENTRY`` / ``DIMENSION(5)``).
        self.dimensioned = False
        #: Declared BUILTIN.
        self.builtin = False
        #: Declared with RETURNS(...): a function.
        self.returns = False
        #: Names in ``INIT(...)`` / ``INITIAL(...)``, upper-cased.
        self.init: list[str] = []
        #: The placeholder for a procedure / ENTRY parameter with no DECLARE:
        #: a CALL of it gives it the ENTRY attribute from context (#48).
        self.param = False

    def copy(self) -> "EntryDecl":
        """Return an independent shallow copy of this declaration."""
        clone = EntryDecl()
        clone.entry = self.entry
        clone.external = self.external
        clone.external_name = self.external_name
        clone.variable = self.variable
        clone.dimensioned = self.dimensioned
        clone.builtin = self.builtin
        clone.returns = self.returns
        clone.init = list(self.init)
        clone.param = self.param
        return clone


def scan_entry_declarations(
    tokens: list[Token], pos: int, *, include_data: bool = False
) -> dict[str, EntryDecl]:
    """Return ``{name: EntryDecl}`` for the DECLARE at *pos*.

    Reads every comma-separated item, factored lists included
    (``DCL (A, B) BUILTIN;``). Only names declared ENTRY or BUILTIN are
    returned, unless *include_data*: then every other name (including
    level-numbered structure items) gets an ``EntryDecl`` with neither set
    (a data item, which shadows an outer ENTRY of the same name, #45).
    """
    decls: dict[str, EntryDecl] = {}
    item: list[Token] = []
    depth = 0
    pos += 1
    while pos < len(tokens):
        tok = tokens[pos]
        if tok.type in (TokenType.SEMICOLON, TokenType.EOF):
            break
        if tok.type == TokenType.LPAREN:
            depth += 1
        elif tok.type == TokenType.RPAREN:
            depth -= 1
        if tok.type == TokenType.COMMA and depth == 0:
            _read_entry_item(item, decls, include_data)
            item = []
        else:
            item.append(tok)
        pos += 1
    _read_entry_item(item, decls, include_data)
    return decls


_MAX_FACTORING_DEPTH = 16

#: Attributes that imply an ENTRY declaration is an ENTRY VARIABLE in PL/I.
_ENTRY_VARIABLE_ATTRS = frozenset(
    {
        "VARIABLE",
        "BASED",
        "AUTOMATIC",
        "AUTO",
        "STATIC",
        "CONTROLLED",
        "CTL",
        "DEFINED",
        "DEF",
        "PARAMETER",
        "PARAM",
        "ASSIGNABLE",
        "ASGN",
        "DIMENSION",
        "DIM",
    }
)


def _split_factored_group(
    item: list[Token],
) -> tuple[list[list[Token]], list[Token]] | None:
    """Split ``(sub1, sub2, ...) outer_attrs`` into sub-items and outer tokens.

    Returns ``None`` if the leading ``(`` has no matching ``)``.
    """
    sub_items: list[list[Token]] = []
    current: list[Token] = []
    depth = 0
    for k, tok in enumerate(item):
        if tok.type == TokenType.LPAREN:
            depth += 1
            if depth > 1:
                current.append(tok)
        elif tok.type == TokenType.RPAREN:
            depth -= 1
            if depth == 0:
                if current:
                    sub_items.append(current)
                return sub_items, item[k + 1 :]
            current.append(tok)
        elif tok.type == TokenType.COMMA and depth == 1:
            if current:
                sub_items.append(current)
            current = []
        else:
            current.append(tok)
    return None


def _apply_entry_attributes(item: list[Token], start: int, decl: EntryDecl) -> None:
    """Apply top-level attributes from ``item[start:]`` onto *decl*."""
    if start < len(item) and item[start].type == TokenType.LPAREN:
        # Dimension attribute directly after the name (e.g. ``DCL ARR(5) ENTRY``).
        decl.variable = True
        decl.dimensioned = True
    depth = 0
    for k in range(start, len(item)):
        tok = item[k]
        if tok.type == TokenType.LPAREN:
            depth += 1
            continue
        if tok.type == TokenType.RPAREN:
            depth -= 1
            continue
        if depth:
            continue
        _apply_single_attribute(item, k, tok, decl)
    if not decl.entry:
        decl.variable = False
        decl.dimensioned = False


def _apply_single_attribute(
    item: list[Token], k: int, tok: Token, decl: EntryDecl
) -> None:
    """Update *decl* for one top-level attribute token at ``item[k]``."""
    if tok.type == TokenType.ENTRY:
        decl.entry = True
    elif tok.type == TokenType.RETURNS:
        decl.returns = True
    elif _is_external(tok):
        decl.external = True
        ext_name = _string_argument(item, k + 1)
        if ext_name is not None:
            decl.external_name = ext_name
    elif tok.type == TokenType.IDENTIFIER:
        word = tok.value.upper()
        if word in _ENTRY_VARIABLE_ATTRS:
            decl.variable = True
            if word in ("DIMENSION", "DIM"):
                decl.dimensioned = True
        elif word == "BUILTIN":
            decl.builtin = True
        elif word in ("INIT", "INITIAL"):
            decl.init = _names_argument(item, k + 1)
            decl.variable = True


def _read_entry_item(
    item: list[Token],
    decls: dict[str, EntryDecl],
    include_data: bool = False,
    _depth: int = 0,
    _in_structure: bool = False,
) -> None:
    if not item or _depth > _MAX_FACTORING_DEPTH:
        return
    if item[0].type == TokenType.NUMBER:
        level = item[0].value
        subordinate = _in_structure or (
            level.isascii() and level.isdigit() and int(level) > 1
        )
        _read_entry_item(item[1:], decls, include_data, _depth, subordinate)
        return
    if item[0].type == TokenType.LPAREN:
        factored = _split_factored_group(item)
        if factored is None:
            return
        sub_items, outer_attrs = factored
        for sub in sub_items:
            _read_entry_item(
                sub + outer_attrs, decls, include_data, _depth + 1, _in_structure
            )
        return
    if item[0].type not in _NAME_TYPES:
        return
    name = item[0].value.upper()
    decl = EntryDecl()
    _apply_entry_attributes(item, 1, decl)
    if _in_structure and decl.entry:
        decl.variable = True
    if decl.entry or decl.builtin or include_data:
        decls[name] = decl


def _names_argument(item: list[Token], k: int) -> list[str]:
    """Return the plain names listed in ``( A, B )`` starting at ``item[k]``."""
    if k >= len(item) or item[k].type != TokenType.LPAREN:
        return []
    names: list[str] = []
    k += 1
    while k < len(item) and item[k].type != TokenType.RPAREN:
        if item[k].type in _NAME_TYPES:
            names.append(item[k].value.upper())
        elif item[k].type != TokenType.COMMA:
            return []
        k += 1
    return names
