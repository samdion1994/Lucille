"""Narrow DECLARE scan: local entry names declared with an external alias."""

from ...lexer import Token, TokenType

#: Keywords that open a DECLARE statement.
DECLARE_KEYWORDS = frozenset({"DCL", "DECLARE"})


def scan_entry_aliases(tokens: list[Token], pos: int) -> dict[str, str]:
    """Return ``{local name: external name}`` for the DECLARE at *pos*.

    *pos* is the ``DCL``/``DECLARE`` token. One shape is read, once per
    comma-separated item: ``name ... ENTRY ...``. With ``EXTERNAL('x')``
    (``EXT`` too, attributes in any order) the value is ``X``; without an
    alias it is the name itself, which marks a plain declaration that
    shadows an outer alias. Everything else (factored ``(A, B)`` lists,
    level-numbered structures, data that is not an ENTRY) contributes
    nothing.
    """
    aliases: dict[str, str] = {}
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
            _read_item(item, aliases)
            item = []
        else:
            item.append(tok)
        pos += 1
    _read_item(item, aliases)
    return aliases


def _read_item(item: list[Token], aliases: dict[str, str]) -> None:
    if not item or item[0].type != TokenType.IDENTIFIER:
        return
    name = item[0].value.upper()
    is_entry = False
    external: str | None = None
    depth = 0
    for k, tok in enumerate(item[1:], start=1):
        if tok.type == TokenType.LPAREN:
            depth += 1
            continue
        if tok.type == TokenType.RPAREN:
            depth -= 1
            continue
        if depth:
            continue
        if tok.type == TokenType.ENTRY:
            is_entry = True
        elif _is_external(tok):
            external = _string_argument(item, k + 1)
    if is_entry:
        # An unaliased ENTRY maps to itself, so it shadows an outer alias of
        # the same name in a nested block (the innermost declaration wins,
        # #58); the resolver treats ``real == name`` as "no alias".
        aliases[name] = external or name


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


def _read_generic(item: list[Token], generics: dict[str, list[str]]) -> None:
    if (
        len(item) < 3
        or item[0].type != TokenType.IDENTIFIER
        or item[1].type != TokenType.IDENTIFIER
        or item[1].value.upper() != "GENERIC"
        or item[2].type != TokenType.LPAREN
    ):
        return
    members: list[str] = []
    depth = 0
    expect_member = True
    for tok in item[3:]:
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
        elif expect_member and tok.type == TokenType.IDENTIFIER:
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
    returned, unless *include_data*: then every other name gets an
    ``EntryDecl`` with neither set (a data item, which shadows an outer
    ENTRY of the same name, #45). Level-numbered structures contribute
    nothing.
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
        if word in ("VARIABLE", "BASED"):
            decl.variable = True
        elif word == "BUILTIN":
            decl.builtin = True
        elif word in ("INIT", "INITIAL"):
            decl.init = _names_argument(item, k + 1)


def _read_entry_item(
    item: list[Token],
    decls: dict[str, EntryDecl],
    include_data: bool = False,
    _depth: int = 0,
) -> None:
    if not item or _depth > _MAX_FACTORING_DEPTH:
        return
    if item[0].type == TokenType.LPAREN:
        factored = _split_factored_group(item)
        if factored is None:
            return
        sub_items, outer_attrs = factored
        for sub in sub_items:
            _read_entry_item(sub + outer_attrs, decls, include_data, _depth + 1)
        return
    if item[0].type != TokenType.IDENTIFIER:
        return
    name = item[0].value.upper()
    decl = EntryDecl()
    _apply_entry_attributes(item, 1, decl)
    if decl.entry or decl.builtin or include_data:
        decls[name] = decl


def _names_argument(item: list[Token], k: int) -> list[str]:
    """Return the plain names listed in ``( A, B )`` starting at ``item[k]``."""
    if k >= len(item) or item[k].type != TokenType.LPAREN:
        return []
    names: list[str] = []
    k += 1
    while k < len(item) and item[k].type != TokenType.RPAREN:
        if item[k].type == TokenType.IDENTIFIER:
            names.append(item[k].value.upper())
        elif item[k].type != TokenType.COMMA:
            return []
        k += 1
    return names
