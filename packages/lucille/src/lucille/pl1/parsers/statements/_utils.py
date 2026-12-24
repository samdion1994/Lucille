"""Shared utilities for PL/1 statement parsers."""

import re

from ...lexer import Token, TokenType


def parse_paren_list(tokens: list[Token], pos: int) -> tuple[list[str], int]:
    """If the current token is '(', collect comma-separated items until ')'.

    Returns (items, next_position).
    """
    items, pos = parse_paren_items(tokens, pos)
    return [text for text, _ in items], pos


def parse_paren_items(
    tokens: list[Token], pos: int
) -> tuple[list[tuple[str, bool]], int]:
    """Like :func:`parse_paren_list`, with an is-literal flag per item.

    An item that is exactly one string literal is flagged ``True``, so the
    literal ``'ABC'`` (whose quotes the lexer has removed) can be told apart
    from the variable ``ABC``. An empty-string argument (``''``) is kept as
    an empty item instead of being dropped. ``()`` yields no items. Any
    other item is rendered as coded by :func:`render_tokens`: its string
    constants keep their quotes and B/X/... suffix (``S || 'x'``, ``'0F'X``).
    """
    if pos >= len(tokens) or tokens[pos].type != TokenType.LPAREN:
        return [], pos

    pos += 1  # skip (
    items: list[tuple[str, bool]] = []
    depth = 1
    current: list[Token] = []
    saw_comma = False

    def flush() -> None:
        # One plain string literal is given unquoted and flagged (#25); any
        # other item keeps its string, bit and hex constants as coded (#51).
        literal = len(current) == 1 and current[0].type == TokenType.STRING_LITERAL
        text = current[0].value if literal else render_tokens(current)
        items.append((text, literal))

    while pos < len(tokens) and depth > 0:
        tok = tokens[pos]
        if tok.type == TokenType.LPAREN:
            depth += 1
        elif tok.type == TokenType.RPAREN:
            depth -= 1
            if depth == 0:
                break
        elif tok.type == TokenType.COMMA and depth == 1:
            flush()
            current = []
            saw_comma = True
            pos += 1
            continue
        current.append(tok)
        pos += 1

    if current or saw_comma:
        flush()

    if pos < len(tokens) and tokens[pos].type == TokenType.RPAREN:
        pos += 1  # skip )

    return items, pos


def _append_rendered_token(tokens: list[Token], pos: int, parts: list[str]) -> int:
    """Append token *pos* (plus any string-literal suffix) to *parts* and return next index."""
    tok = tokens[pos]
    if tok.type == TokenType.STRING_LITERAL:
        parts.append(quote_literal(tok))
        suffix = _literal_suffix(tok, tokens, pos + 1)
        if suffix:
            parts[-1] += suffix
            pos += 1
    elif _joins_previous(tokens, pos) and parts:
        parts[-1] += tok.value
    else:
        parts.append(tok.value)
    return pos + 1


def collect_condition(
    tokens: list[Token], pos: int, stop: TokenType
) -> tuple[str, int]:
    """Collect tokens forming a condition expression until *stop* token.

    Returns (condition_string, next_position).
    The stop token is consumed (position advanced past it).
    """
    parts: list[str] = []
    depth = 0
    while pos < len(tokens):
        tok = tokens[pos]
        if tok.type == TokenType.LPAREN:
            depth += 1
            parts.append("(")
            pos += 1
            continue
        if tok.type == TokenType.RPAREN:
            if depth > 0:
                depth -= 1
                parts.append(")")
                pos += 1
                if depth == 0 and stop == TokenType.RPAREN:
                    break
                continue
            # Unmatched ) -- stop here
            if stop == TokenType.RPAREN:
                pos += 1
            break
        if tok.type == stop and depth == 0:
            pos += 1
            break
        if tok.type in (TokenType.SEMICOLON, TokenType.EOF):
            if stop != TokenType.SEMICOLON:
                break
            pos += 1
            break
        pos = _append_rendered_token(tokens, pos, parts)
    return " ".join(parts).strip(), pos


def render_tokens(tokens: list[Token]) -> str:
    """Render a token run as coded: one blank between tokens, string
    constants quoted with their B/X/... suffix, and ``||`` kept whole."""
    parts: list[str] = []
    i = 0
    while i < len(tokens):
        tok = tokens[i]
        if tok.type == TokenType.STRING_LITERAL:
            text = quote_literal(tok)
            suffix = _literal_suffix(tok, tokens, i + 1)
            if suffix:
                text += suffix
                i += 1
            parts.append(text)
        elif tok.type == TokenType.LPAREN:
            parts.append("(")
        elif tok.type == TokenType.RPAREN:
            parts.append(")")
        elif _joins_previous(tokens, i) and parts:
            parts[-1] += tok.value
        else:
            parts.append(tok.value)
        i += 1
    return " ".join(parts).strip()


#: Two-character operators the lexer splits into one-character tokens; a
#: gap-free pair is rendered whole (#51 for ``||``, #54 for the rest).
_TWO_CHAR_OPERATORS = frozenset(
    {
        "||",
        "!!",
        "<=",
        ">=",
        "^=",
        "\u00ac=",
        "~=",
        "^<",
        "\u00ac<",
        "~<",
        "^>",
        "\u00ac>",
        "~>",
        "<>",
        "->",
        "**",
    }
)


def _adjacent(tokens: list[Token], pos: int) -> bool:
    """True when token *pos* starts right where token *pos* - 1 ends."""
    if pos == 0:
        return False
    tok, prev = tokens[pos], tokens[pos - 1]
    return tok.line == prev.line and tok.offset == prev.offset + len(prev.value)


def _is_exponent_marker(tokens: list[Token], pos: int) -> bool:
    """True for the ``E`` / ``E2`` written right after a number (``1.5E-3``)."""
    tok = tokens[pos]
    return (
        pos > 0
        and tok.type == TokenType.IDENTIFIER
        and tok.value[:1] in ("E", "e")
        and (tok.value[1:] == "" or tok.value[1:].isdigit())
        and tokens[pos - 1].type == TokenType.NUMBER
        and _adjacent(tokens, pos)
    )


#: The letters the lexer splits off a numeric constant: an optional exponent
#: (``E``, ``E3``) and then a binary (``B``) and/or imaginary (``I``) suffix,
#: as in ``1011B``, ``3I``, ``1.5E3B``, ``2E+3I`` and ``101BI`` (#63).
_NUMBER_SUFFIX_RE = re.compile(r"(?:[Ee]\d*)?(?:[Bb]?[Ii]?)")


def _is_number_suffix(tokens: list[Token], pos: int) -> bool:
    """True for an identifier written right after a number that is the rest
    of the constant (its exponent and/or ``B`` / ``I`` suffix)."""
    tok = tokens[pos]
    return (
        pos > 0
        and tok.type == TokenType.IDENTIFIER
        and tokens[pos - 1].type == TokenType.NUMBER
        and _NUMBER_SUFFIX_RE.fullmatch(tok.value) is not None
        and _adjacent(tokens, pos)
    )


def _is_exponent_sign(tokens: list[Token], pos: int) -> bool:
    """True for the sign of a bare ``E`` exponent (the ``-`` of ``1.5E-3``)."""
    return (
        tokens[pos].value in ("+", "-")
        and tokens[pos].type == TokenType.UNKNOWN
        and _adjacent(tokens, pos)
        and tokens[pos - 1].value in ("E", "e")
        and _is_exponent_marker(tokens, pos - 1)
    )


def _joins_previous(tokens: list[Token], pos: int) -> bool:
    """True when token *pos* continues the text of the token before it.

    That is the second character of a gap-free two-character operator
    (``||``, ``<=``, ``->``, ``**``, ...) and the pieces of a float constant
    with an exponent or a ``B`` / ``I`` suffix (``1.5E-3``, ``5E2``, ``1011B``,
    ``3I``), which the lexer splits.
    """
    if not _adjacent(tokens, pos):
        return False
    tok, prev = tokens[pos], tokens[pos - 1]
    if (
        tok.type == TokenType.UNKNOWN
        and prev.type == TokenType.UNKNOWN
        and prev.value + tok.value in _TWO_CHAR_OPERATORS
        # ``<=>``-style runs: the previous token must not itself be the
        # second half of an operator.
        and not _joins_previous(tokens, pos - 1)
    ):
        return True
    if _is_number_suffix(tokens, pos) or _is_exponent_sign(tokens, pos):
        return True
    return (
        tok.type == TokenType.NUMBER
        and pos > 1
        and _is_exponent_sign(tokens, pos - 1)
        and tok.value.isdigit()
    )


#: Suffixes of PL/I string constants: bit (B, B1-B4), hex (X, BX, B4, GX, XU,
#: XN), graphic (G, GX), mixed (M), widechar (W, WX), ASCII (A), EBCDIC (E).
_LITERAL_SUFFIXES = frozenset(
    {
        "B",
        "B1",
        "B2",
        "B3",
        "B4",
        "X",
        "BX",
        "GX",
        "XU",
        "XN",
        "G",
        "M",
        "W",
        "WX",
        "A",
        "E",
    }
)


def quote_literal(tok: Token) -> str:
    """Rebuild a string literal as coded: quoted, embedded quotes doubled."""
    return "'" + tok.value.replace("'", "''") + "'"


def _literal_suffix(tok: Token, tokens: list[Token], pos: int) -> str:
    """Return the B/X/GX... suffix written right after literal *tok*, if any."""
    if pos >= len(tokens):
        return ""
    nxt = tokens[pos]
    if nxt.type != TokenType.IDENTIFIER or nxt.value.upper() not in _LITERAL_SUFFIXES:
        return ""
    if (
        tok.location is not None
        and tok.location.length is not None
        and tok.location.length > 0
    ):
        end = tok.offset + tok.location.length
        return nxt.value.upper() if nxt.offset == end else ""
    # Fallback for hand-constructed Tokens without coded source length.
    end = tok.offset + 2 + len(tok.value) + tok.value.count("'") + tok.value.count('"')
    return nxt.value.upper() if nxt.line == tok.line and nxt.offset <= end else ""


def raw_between(source: str, start_offset: int, tokens: list[Token], pos: int) -> str:
    """Extract the raw source text for a statement span."""
    if pos < len(tokens):
        end = tokens[pos].offset
    else:
        end = len(source)
    return source[start_offset:end].strip()
