"""Paragraph/section boundary detection for the PROCEDURE DIVISION.

Collaborator module of
:class:`~lucille.cobol.parsers.divisions.procedure.ProcedureDivisionParser`:
the lookahead predicates that decide whether the token stream is positioned
at a new paragraph, a section header, or a statement keyword.
"""

from lucille.cobol.frontend.interfaces import ITokenStream
from lucille.cobol.lexer import Token
from lucille.cobol.parsers.statements._utils import (
    LITERAL_TOKEN_TYPES,
    NORMALIZED_AREA_B_COLUMN,
    SCOPE_TERMINATORS,
    STATEMENT_KEYWORDS,
    peek_past_noise,
)

# Token types that can carry a procedure (paragraph/section) name. COBOL
# allows all-digit procedure names (``1000 THRU 1999`` style numbering is
# idiomatic in PERFORM THRU code); the lexer emits those as NUMERIC_LITERAL
# (or LEVEL_NUMBER for 1-2 digit values), never IDENTIFIER.
_NAME_TOKEN_TYPES = ("IDENTIFIER", "NUMERIC_LITERAL", "LEVEL_NUMBER")


def _is_procedure_name_token(token: Token | None) -> bool:
    """True if *token* can be a procedure name: an identifier, or an
    all-digit token (numeric paragraph names like ``1000``).

    A reserved statement verb can never legally be a paragraph name, so it
    is excluded even when the lexer has no dedicated ``TokenType`` for it
    and it would otherwise lex as a plain ``IDENTIFIER`` (e.g. ``PURGE``,
    ``RAISE``, ``RESUME``). Without this guard a bare unsupported verb
    immediately followed by its own terminating period -- ``RESUME.`` -- is
    indistinguishable by shape alone from a paragraph header ``RESUME.``,
    which stops the PROCEDURE DIVISION's statement loop from ever consuming
    it and can leave the token stream cursor unable to advance. Mirrors the
    same guard :func:`~lucille.cobol.parsers.statements._utils.
    looks_like_paragraph_boundary` already applies (audit
    finding H9 in the CHANGELOG).
    """
    if token is None or not token.value:
        return False
    if token.value.upper() in STATEMENT_KEYWORDS:
        return False
    # A reserved scope terminator is never a name either: ``END-DISPLAY`` /
    # ``.`` on the next line ends a statement, it does not open a paragraph.
    if token.value.upper() in SCOPE_TERMINATORS:
        return False
    if token.type.name == "IDENTIFIER":
        return True
    return token.type.name in _NAME_TOKEN_TYPES and token.value.isdigit()


def _is_header_terminator(token: Token) -> bool:
    """True when *token* is a period or the non-literal ``SECTION`` keyword."""
    return token.value == "." or (
        token.type not in LITERAL_TOKEN_TYPES
        and bool(token.value)
        and token.value.upper() == "SECTION"
    )


def _follows_header_terminator(token_stream: ITokenStream, start_idx: int) -> bool:
    """True if a procedure name at *start_idx - 1* is followed by ``.`` or ``SECTION``."""
    next_next_idx = start_idx
    while next_next_idx < 10:
        next_next_token = token_stream.peek(next_next_idx)
        if not next_next_token:
            return True  # Assume it's a paragraph name
        if next_next_token.type.name in ("NEWLINE", "WHITESPACE"):
            next_next_idx += 1
            continue
        return _is_header_terminator(next_next_token)
    return False


def _paragraph_starts_after_period(token_stream: ITokenStream) -> bool:
    """True when a period at offset 0 is followed by a paragraph or section header."""
    # Skip the period and any whitespace/newlines
    next_idx = 1
    while next_idx < 10:  # Reasonable lookahead
        next_token = token_stream.peek(next_idx)
        if not next_token:
            return False
        if next_token.type.name in ("NEWLINE", "WHITESPACE", "COMMENT"):
            next_idx += 1
            continue
        # Found a non-whitespace token
        if _is_procedure_name_token(next_token):
            # Check if it's followed by SECTION or a period (paragraph name pattern)
            return _follows_header_terminator(token_stream, next_idx + 1)
        return False
    return False


def is_paragraph_or_section_start(token_stream: ITokenStream) -> bool:
    """Check if current position starts a new paragraph or section.

    A paragraph/section starts when a procedure name (an identifier, or an
    all-digit numeric paragraph name) is followed by either:
    - A period (paragraph end/start)
    - SECTION keyword (section definition)

    Handles the case where current position is at a period (end of previous
    paragraph), and next token is a paragraph name identifier.

    Args:
        token_stream: Token stream to check

    Returns:
        True if at paragraph/section start
    """
    if token_stream.is_empty():
        return False

    token = token_stream.peek(0)
    if not token:
        return False

    # Case 1: If current token is a PERIOD, check if the next token after it
    # is an IDENTIFIER (new paragraph name)
    if token.value == ".":
        return _paragraph_starts_after_period(token_stream)

    # Case 2: Original logic - current token is a procedure name (an
    # identifier, or an all-digit numeric paragraph name)
    if not _is_procedure_name_token(token):
        return False

    # Look ahead for SECTION or period, past line breaks: the separator
    # period of a header may sit on the next line (``P2`` / ``.``, as in
    # AWS CardDemo's COTRTLIC), and it is still a header.
    offset = 1
    next_token = token_stream.peek(offset)
    while next_token is not None and next_token.type.name == "NEWLINE":
        offset += 1
        next_token = token_stream.peek(offset)
    if not next_token:
        return False

    return _is_header_terminator(next_token)


def is_leftover_word(token_stream: ITokenStream, *, fixed_format: bool = False) -> bool:
    """True when the name at the cursor is a word a statement parser left
    behind, not a paragraph header.

    A header starts a sentence: the token before it is a period, or it is
    the first word on its line. ``STOP RUN 33.``, ``START F FIRST.`` or
    ``ACCEPT X UPDATE.`` leave a word that is followed by a period and so
    looks like a header by shape alone; it used to open a phantom paragraph
    (``33``) that took the rest of the code, with no diagnostic.
    """
    token = token_stream.peek(0)
    if token is None or token.value == ".":
        return False
    if (token.value or "").upper() in SCOPE_TERMINATORS:
        # A reserved scope terminator never names a paragraph: ``END-DISPLAY``
        # / ``.`` left by a DISPLAY whose phrases were not parsed used to
        # open a paragraph ``END-DISPLAY`` in free format.
        return True
    previous = token_stream.peek(-1)
    if previous is not None and previous.type.name in _LAYOUT_TOKENS:
        # First word on its line: in fixed format, a header only if it is
        # in Area A or the sentence before it ended. ``STOP`` / ``ERROR.``
        # on the next line, in Area B, is the rest of the STOP sentence,
        # not a paragraph ``ERROR`` (found by the harness's split-lines
        # rewrite). Free format has no areas: it stays a header.
        return fixed_format and _continues_open_sentence(token_stream, token)
    if previous is None or previous.value in (".", ""):
        return False
    line = getattr(getattr(token, "location", None), "line", None)
    previous_line = getattr(getattr(previous, "location", None), "line", None)
    return line is not None and line == previous_line


_LAYOUT_TOKENS = ("NEWLINE", "WHITESPACE", "COMMENT")


def _continues_open_sentence(token_stream: ITokenStream, token: Token) -> bool:
    """True when *token*, the first word on its line, is in Area B and the
    last word before it is not a separator period: the sentence it
    continues is still open, so it cannot be a header. Either condition
    alone keeps today's lenient reading (a header in Area B after a period,
    or a header in Area A after a sentence missing its period)."""
    column = getattr(getattr(token, "location", None), "column", None)
    if column is None or column < NORMALIZED_AREA_B_COLUMN:
        return False
    offset = -1
    before = token_stream.peek(offset)
    while before is not None and before.type.name in _LAYOUT_TOKENS:
        offset -= 1
        before = token_stream.peek(offset)
    return before is not None and before.value not in (".", "")


def is_not_a_header(token_stream: ITokenStream) -> bool:
    """True when the word at the cursor cannot be a procedure header: the
    next word (past line breaks) is neither the separator period nor
    ``SECTION``.

    A procedure name is a header only when its period follows it (on the
    same line or the next); ``GIVING 2.`` after ``GOBACK``, or ``ON`` /
    ``EXCEPTION ...`` left by a statement parser, is the rest of a sentence,
    not a paragraph named ``GIVING`` or ``ON``.
    """
    token = token_stream.peek(0)
    if token is None or token.value in (".", ""):
        return False
    offset = 1
    nxt = token_stream.peek(offset)
    while nxt is not None and nxt.type.name in ("NEWLINE", "WHITESPACE", "COMMENT"):
        offset += 1
        nxt = token_stream.peek(offset)
    if nxt is None or nxt.type.name == "EOF":
        return False
    if nxt.value == ".":
        return False
    return nxt.type in LITERAL_TOKEN_TYPES or (nxt.value or "").upper() != "SECTION"


def is_header_missing_period(
    token_stream: ITokenStream,
    *,
    fixed_format: bool = False,
    declared_names: frozenset[str] = frozenset(),
) -> bool:
    """True when the word at the cursor is a paragraph name written without
    its period: a procedure name alone on its line (in Area A for fixed
    format), not a declared data name, with a statement verb starting the
    next line.

    COBOL requires that period, so a compiler rejects the program; the
    parser reports it rather than guessing the period (#31). Any other
    shape (more words on the line, an Area B word, a data name) is left
    to the generic unparsed-tokens warning.
    """
    token = token_stream.peek(0)
    if token is None or not _is_procedure_name_token(token):
        return False
    if (token.value or "").upper() in declared_names:
        return False
    previous = token_stream.peek(-1)
    if previous is not None and previous.type.name not in _LAYOUT_TOKENS:
        return False
    column = getattr(getattr(token, "location", None), "column", None)
    if fixed_format and (column is None or column >= NORMALIZED_AREA_B_COLUMN):
        return False
    offset = 1
    nxt = token_stream.peek(offset)
    while nxt is not None and nxt.type.name == "WHITESPACE":
        offset += 1
        nxt = token_stream.peek(offset)
    if nxt is None or nxt.type.name != "NEWLINE":
        return False
    while nxt is not None and nxt.type.name in _LAYOUT_TOKENS:
        offset += 1
        nxt = token_stream.peek(offset)
    return nxt is not None and (nxt.value or "").upper() in STATEMENT_KEYWORDS


def is_section_marker(token_stream: ITokenStream) -> bool:
    """Check if current token starts a section definition.

    A section marker is a valid procedure name followed (past layout tokens)
    by the non-literal ``SECTION`` keyword. Statement verbs and string literals
    like ``DISPLAY "SECTION".`` or ``MOVE "SECTION" TO WS-X.`` are never
    section headers.

    Args:
        token_stream: Token stream to check

    Returns:
        True if current position marks a section start
    """
    if token_stream.is_empty():
        return False

    token = token_stream.peek(0)
    if not _is_procedure_name_token(token):
        return False

    next_tok, _ = peek_past_noise(token_stream, 1)
    return bool(
        next_tok
        and next_tok.type not in LITERAL_TOKEN_TYPES
        and next_tok.value
        and next_tok.value.upper() == "SECTION"
    )


def is_statement_keyword(word: str) -> bool:
    """Check if word is a known statement keyword.

    Args:
        word: Word to check

    Returns:
        True if word is a statement keyword
    """
    return word.upper() in STATEMENT_KEYWORDS
