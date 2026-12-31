"""COBOL source-text manipulation: the ``REPLACE`` compiler-directing statement
and stripping of un-expanded ``COPY`` statements.

Both are *text-manipulation* operations a real COBOL compiler applies to the
program's source text **before** the syntax analyser runs — analogous to the
COPY/REPLACE "text manipulation" phase in the standard. This module implements
the pieces the standalone (non-copybook-expanding) parse pipeline needs:

* :func:`apply_replace_statements` — applies ``REPLACE ==pseudo-text-1== BY
  ==pseudo-text-2==.`` (one or more operand pairs) and cancels them at
  ``REPLACE OFF.``. Matching is on the COBOL *text-word* stream: it is
  whitespace-, comma-, and semicolon-insensitive between words, so a
  multi-word / multi-line pseudo-text matches the source regardless of layout.
* :func:`strip_unexpanded_copy_statements` — blanks ``COPY`` statements the
  parser is **not** going to expand (``parse_cobol`` does not resolve
  copybooks) so their body — in particular a ``REPLACING ==pseudo-text==``
  operand that legally contains statement keywords and periods — never leaks
  into the token stream as a malformed statement. Reuses the same
  pseudo-text-aware :class:`CopyStatementLexer` the expansion path uses, so
  there is a single COPY parser rather than a divergent second one.

Both passes preserve the physical line count of their input (every newline in a
removed/replaced span is re-emitted) so downstream error line numbers stay
aligned with the normalized source.
"""

import re

from ..lexer import mask_comment_entries
from .copy_statement_parser import (
    _COPY_WORD_RE,
    _LITERAL_PREFIXES,
    CopyStatementLexer,
    _is_literal_word,
    _quote_index,
)

# COBOL separators that are equivalent to a space when matching text words: the
# space, comma, and semicolon separators (plus the layout characters produced
# by ``normalize_fixed_format``). A separator period is handled specially — it
# is itself a text word — so it is deliberately absent here.
_WORD_SEPARATORS = frozenset(" \t\r\n,;")
_QUOTES = ("'", '"')
# A parenthesis is a separator AND a text word of its own (IBM "text words"),
# so ``WS-A(1)`` is the words ``WS-A`` ``(`` ``1`` ``)`` and ``==WS-A==``
# finds the subscripted reference too.
_PARENS = ("(", ")")


def _colon_tag_end(text: str, i: int) -> int:
    """The index just past an IBM partial-word tag ``:TAG:`` opening at
    ``text[i]``, or -1. Inside a tag the colons belong to the word
    (``:PFX:-NAME``); anywhere else a colon is a separator (#340)."""
    j = i + 1
    n = len(text)
    while j < n and (text[j].isalnum() or text[j] in "-_"):
        j += 1
    return j + 1 if j > i + 1 and j < n and text[j] == ":" else -1


def _tokenize_text_words(text: str) -> list[tuple[str, int, int]]:
    """Split *text* into COBOL *text words* with their character offsets.

    A text word is one of:

    * a literal (``"..."`` / ``'...'``, doubled quotes kept intact) — one word,
      ending at the end of its line when it is not closed;
    * a *separator period* (a ``.`` that is not a decimal point) — one word;
    * a parenthesis — one word;
    * a colon (reference modification ``X(POS:LEN)``) — one word, except in
      an IBM partial-word tag ``:TAG:``, which stays inside its word;
    * otherwise a maximal run of non-separator characters.

    An inline comment (``*>`` to the end of the line) yields no word.
    Space, comma, and semicolon separators are treated as equivalent to a
    single space and are not emitted, matching COBOL's rule that these
    separators are interchangeable for pseudo-text comparison.

    Returns a list of ``(word_text, start_index, end_index)`` tuples.
    """
    words: list[tuple[str, int, int]] = []
    i = 0
    n = len(text)
    while i < n:
        c = text[i]
        if c in _WORD_SEPARATORS:
            i += 1
            continue
        if c == "*" and text.startswith("*>", i):
            # An inline comment runs to the end of its line and holds no
            # text words: an apostrophe in it (``*> don't``) must not open a
            # literal that swallows the lines after it (#78).
            newline = text.find("\n", i)
            i = n if newline < 0 else newline
            continue
        if c in _QUOTES:
            j = _literal_end(text, i)
            words.append((text[i:j], i, j))
            i = j
            continue
        if c == "." and not (i + 1 < n and text[i + 1].isdigit()):
            # A bare period is a separator period (its own text word); a
            # leading decimal point followed by a digit (``.5``) starts a
            # numeric literal.
            words.append((".", i, i + 1))
            i += 1
            continue
        if c in _PARENS or (c == ":" and _colon_tag_end(text, i) < 0):
            words.append((c, i, i + 1))
            i += 1
            continue
        j = _word_end(text, i)
        words.append((text[i:j], i, j))
        i = j
    return words


def _word_end(text: str, i: int) -> int:
    """The end of the ordinary text word starting at ``text[i]``: it runs until
    a separator, quote, parenthesis, colon (outside a ``:TAG:``), or separator
    period."""
    n = len(text)
    j = i
    while j < n:
        cj = text[j]
        if cj in _WORD_SEPARATORS or cj in _QUOTES or cj in _PARENS:
            break
        if cj == ":":
            tag_end = _colon_tag_end(text, j)
            if tag_end < 0:
                break
            j = tag_end
            continue
        if cj == ".":
            nxt = text[j + 1] if j + 1 < n else ""
            # Separator period (followed by whitespace / separator / end /
            # another period) ends the word; a decimal point mid-token
            # (``3.14``) stays part of the word.
            if nxt == "" or nxt in _WORD_SEPARATORS or nxt == ".":
                break
        j += 1
    if j < n and text[j] in _QUOTES and text[i:j].upper() in _LITERAL_PREFIXES:
        # ``X'FF'``, ``N'AB'``...: the prefix and the quoted text are one
        # text word (#253), so ``==X==`` does not match the prefix.
        j = _literal_end(text, j)
    return j


def _literal_end(text: str, i: int) -> int:
    """The index just past the literal whose opening quote is ``text[i]``."""
    quote = text[i]
    n = len(text)
    j = i + 1
    # A literal ends at its closing quote or, unterminated, at the end of
    # its line, as the statement scanner reads it (#78).
    while j < n and text[j] != "\n":
        if text[j] == quote:
            if j + 1 < n and text[j + 1] == quote:
                j += 2
                continue
            return j + 1
        j += 1
    return j


def _word_eq(source_word: str, find_word: str) -> bool:
    """Compare a source text word with a pattern text word.

    Non-literal COBOL words compare case-insensitively; literals compare
    exactly (COBOL alphanumeric literals are case-sensitive).
    """
    source_literal = _is_literal_word(source_word)
    if source_literal or _is_literal_word(find_word):
        if not (source_literal and _is_literal_word(find_word)):
            return False
        # The prefix (``x'..'`` is ``X'..'``) compares case-insensitively.
        s_cut, f_cut = _quote_index(source_word), _quote_index(find_word)
        return (
            source_word[:s_cut].upper() == find_word[:f_cut].upper()
            and source_word[s_cut:] == find_word[f_cut:]
        )
    return source_word.upper() == find_word.upper()


class _ReplacePair:
    """A single ``==find== BY ==replace==`` operand pair, pre-tokenized.

    ``partial_word`` is set for the IBM *partial-word* form ``==:TAG:==``:
    a pseudo-text that is a single word delimited by colons matches that
    text *inside* a source word (``:TAG:-ROWS`` -> ``WS-ROWS``), the way
    ``COPY ... REPLACING ==:TAG:==`` does. ``find_tokens`` is then empty.
    """

    __slots__ = ("find_tokens", "partial_word", "replace_text", "mode")

    def __init__(self, find_text: str, replace_text: str, mode: str = "ALL") -> None:
        self.find_tokens: list[str] = [w[0] for w in _tokenize_text_words(find_text)]
        self.partial_word: str | None = None
        # ``ALL`` (whole text words), ``LEADING`` or ``TRAILING``. For the
        # latter two ``partial_word`` holds the (upper-cased) single text word
        # compared against the leftmost / rightmost characters of each
        # non-literal source word.
        self.mode = mode
        if mode in ("LEADING", "TRAILING"):
            self.partial_word = self.find_tokens[0].upper()
            self.find_tokens = []
        elif (
            len(self.find_tokens) == 1
            and len(self.find_tokens[0]) > 2
            and self.find_tokens[0][0] == ":"
            and self.find_tokens[0][-1] == ":"
        ):
            self.partial_word = self.find_tokens[0].upper()
            self.find_tokens = []
        # Replacement is emitted verbatim as text words joined by single
        # spaces; a period token is joined without a leading space so a
        # sentence terminator stays attached, and so are parentheses on
        # both sides (``WS-B(2)`` stays ``WS-B(2)``).
        replace_words = _tokenize_text_words(replace_text)
        parts: list[str] = []
        prev_end: int | None = None
        for tok, start, end in replace_words:
            if parts and (prev_end == start or tok == "."):
                parts[-1] = parts[-1] + tok
            else:
                parts.append(tok)
            prev_end = end
        self.replace_text = " ".join(parts)


class _ReplaceStatement:
    """A parsed ``REPLACE`` compiler-directing statement occupying
    ``source[start:end]``. ``pairs`` is empty for ``REPLACE OFF.``."""

    __slots__ = ("start", "end", "pairs", "is_off", "also", "last")

    def __init__(
        self,
        start: int,
        end: int,
        pairs: list[_ReplacePair],
        is_off: bool,
        also: bool = False,
        last: bool = False,
    ) -> None:
        self.start = start
        self.end = end
        self.pairs = pairs
        self.is_off = is_off
        # ``REPLACE ALSO ...`` pushes its set onto the active ones and
        # ``REPLACE LAST OFF`` pops the latest (COBOL 2002, GnuCOBOL).
        self.also = also
        self.last = last


# ``EXEC SQL ... END-EXEC`` (or CICS, DLI, ...): the text between is not
# COBOL, so a ``REPLACE(`` there is the SQL function, never the start of a
# REPLACE statement. The scan used to try it as one and warn that it could
# not be parsed.
_EXEC_START_RE = re.compile(
    r"(?<![\w-])EXEC[ \t\r\n]+[A-Z][\w-]*(?![\w-])",
    re.IGNORECASE,
)
_END_EXEC_RE = re.compile(r"(?<![\w-])END-EXEC(?![\w-])", re.IGNORECASE)


def _skip_quoted(source: str, pos: int) -> int:
    """Advance past a single-line quoted literal opening at *pos*."""
    quote = source[pos]
    n = len(source)
    i = pos + 1
    while i < n:
        ch = source[i]
        if ch == "\n":
            return i
        if ch == quote:
            if i + 1 < n and source[i + 1] == quote:
                i += 2
                continue
            return i + 1
        i += 1
    return i


def _find_exec_end(source: str, start: int) -> int | None:
    """Index just past the matching ``END-EXEC`` scanning from *start*."""
    n = len(source)
    i = start
    while i < n:
        ch = source[i]
        if ch in _QUOTES:
            i = _skip_quoted(source, i)
            continue
        if source.startswith("*>", i):
            nl = source.find("\n", i)
            i = n if nl == -1 else nl + 1
            continue
        if ch in ("E", "e"):
            m = _END_EXEC_RE.match(source, i)
            if m is not None:
                return m.end()
        i += 1
    return None


def _skip_pseudo_text(source: str, pos: int) -> int:
    """Return index just past the closing ``==`` for pseudo-text opening at
    *pos*, or ``pos + 2`` when no closing ``==`` exists."""
    n = len(source)
    i = pos + 2
    while i < n:
        if source.startswith("==", i):
            return i + 2
        ch = source[i]
        if ch in _QUOTES:
            i = _skip_quoted(source, i)
            continue
        if source.startswith("*>", i):
            nl = source.find("\n", i)
            i = n if nl == -1 else nl + 1
            continue
        i += 1
    return pos + 2


def _mask_exec_blocks(source: str) -> str:
    """*source* with every EXEC ... END-EXEC block blanked (same length,
    same line breaks), ignoring ``EXEC`` inside literals, ``*>`` comments,
    and ``==...==`` pseudo-text delimiters."""
    if "EXEC" not in source.upper():
        return source
    out: list[str] = []
    n = len(source)
    last = 0
    i = 0
    while i < n:
        ch = source[i]
        if ch in _QUOTES:
            i = _skip_quoted(source, i)
            continue
        if source.startswith("*>", i):
            nl = source.find("\n", i)
            i = n if nl == -1 else nl + 1
            continue
        if source.startswith("==", i):
            i = _skip_pseudo_text(source, i)
            continue
        if ch in ("E", "e"):
            m = _EXEC_START_RE.match(source, i)
            if m is not None:
                end = _find_exec_end(source, m.end())
                if end is not None:
                    out.append(source[last:i])
                    out.append(_blank_span(source[i:end]))
                    last = i = end
                    continue
        i += 1
    if not out:
        return source
    out.append(source[last:])
    return "".join(out)


class _ReplaceScanner:
    """Locates ``REPLACE`` statements in a source string, skipping literals."""

    def __init__(self, source: str) -> None:
        # Comment-entry text is opaque: never a literal, never a REPLACE
        # (#251). Same length, so offsets are offsets into *source*.
        self.source = _mask_exec_blocks(mask_comment_entries(source))
        self.pos = 0
        self.length = len(source)

    def _peek(self, offset: int = 0) -> str:
        idx = self.pos + offset
        return self.source[idx] if idx < self.length else ""

    def _skip_separators(self) -> None:
        """Skip blanks, commas, semicolons and ``*>`` comments.

        A ``*>`` inline comment runs to end of line and may stand wherever a
        separator space can, also between the operands of a REPLACE (#246).
        """
        while self.pos < self.length:
            ch = self.source[self.pos]
            if ch in " \t\r\n,;":
                self.pos += 1
            elif ch == "*" and self._peek(1) == ">":
                newline = self.source.find("\n", self.pos)
                self.pos = self.length if newline == -1 else newline
            else:
                break

    def _match_word(self, word: str) -> bool:
        """Match *word* (case-insensitive) at the current position with a word
        boundary, consuming it (and leading separators) on success."""
        start = self.pos
        self._skip_separators()
        end = self.pos + len(word)
        if self.source[self.pos : end].upper() == word.upper():
            nxt = self.source[end] if end < self.length else ""
            if not (nxt.isalnum() or nxt in ("-", "_")):
                self.pos = end
                return True
        self.pos = start
        return False

    def _pseudo_close_valid(self, after_eq: int, *, expect_by: bool) -> bool:
        """Whether ``==`` ending at *after_eq* is followed by valid REPLACE syntax."""
        save = self.pos
        self.pos = after_eq
        self._skip_separators()
        if expect_by:
            valid = self._match_word("BY")
        else:
            valid = (
                self._peek() == "."
                or self.source.startswith("==", self.pos)
                or self._match_word("LEADING")
                or self._match_word("TRAILING")
            )
        self.pos = save
        return valid

    def _comment_pseudo_close(self, start: int, *, expect_by: bool) -> int | None:
        """Return index of a valid closing ``==`` on the ``*>`` line at *start*, or None."""
        j = start + 2
        while j < self.length and self.source[j] != "\n":
            if self.source.startswith("==", j):
                if self._pseudo_close_valid(j + 2, expect_by=expect_by):
                    return j
                j += 2
                continue
            j += 1
        return None

    def _read_pseudo_text(self, *, expect_by: bool = False) -> str | None:
        """At a ``==`` delimiter, read pseudo-text and return its content
        (without delimiters). Returns ``None`` if not positioned on ``==`` or
        the closing ``==`` is missing."""
        self._skip_separators()
        if self._peek() != "=" or self._peek(1) != "=":
            return None
        i = self.pos + 2
        content_start = i
        while i < self.length:
            ch = self.source[i]
            if ch in _QUOTES:
                i = _skip_quoted(self.source, i)
                continue
            if self.source.startswith("*>", i):
                close_at = self._comment_pseudo_close(i, expect_by=expect_by)
                if close_at is not None:
                    content = self.source[content_start:close_at]
                    self.pos = close_at + 2
                    return content
                nl = self.source.find("\n", i)
                i = self.length if nl == -1 else nl + 1
                continue
            if self.source.startswith("==", i):
                content = self.source[content_start:i]
                self.pos = i + 2
                return content
            i += 1
        return None

    def _read_pair(self) -> _ReplacePair | None:
        """One ``[LEADING|TRAILING] ==x== BY ==y==`` operand pair, or None.
        ``LEADING`` / ``TRAILING`` (IBM, COBOL 2002) qualify one pair: its
        pseudo-text-1 is then a single text word matched against the start /
        end of each source word."""
        mode = "ALL"
        if self._match_word("LEADING"):
            mode = "LEADING"
        elif self._match_word("TRAILING"):
            mode = "TRAILING"
        find_text = self._read_pseudo_text(expect_by=True)
        if find_text is None or not self._match_word("BY"):
            return None
        replace_text = self._read_pseudo_text(expect_by=False)
        if replace_text is None:
            return None
        if mode != "ALL" and not _is_partial_operand(find_text, replace_text):
            return None
        return _ReplacePair(find_text, replace_text, mode)

    def _off_statement(self, start: int, *, last: bool) -> _ReplaceStatement | None:
        """``REPLACE [LAST] OFF.`` once its words are read: the period
        must follow."""
        self._skip_separators()
        if self._peek() != ".":
            return None
        self.pos += 1
        return _ReplaceStatement(start, self.pos, [], is_off=True, last=last)

    def _parse_replace_at(self, start: int) -> _ReplaceStatement | None:
        """Try to parse a REPLACE statement whose ``REPLACE`` keyword has just
        been consumed (``self.pos`` points just past it). ``start`` is the index
        of the ``R`` in ``REPLACE``. Returns the statement or ``None`` when the
        text is not a well-formed REPLACE (leaving ``self.pos`` unchanged is the
        caller's responsibility)."""
        save = self.pos
        if self._match_word("LAST"):
            if not self._match_word("OFF"):
                self.pos = save
                return None
            return self._off_statement(start, last=True)
        if self._match_word("OFF"):
            return self._off_statement(start, last=False)
        also = self._match_word("ALSO")

        pairs: list[_ReplacePair] = []
        while True:
            pair = self._read_pair()
            if pair is None:
                return None
            pairs.append(pair)

            self._skip_separators()
            if self._peek() == ".":
                self.pos += 1
                return _ReplaceStatement(
                    start, self.pos, pairs, is_off=False, also=also
                )
            # Otherwise another operand pair must follow (its opening ``==``,
            # possibly qualified by LEADING / TRAILING).
            if not (self._peek() == "=" and self._peek(1) == "="):
                save = self.pos
                qualified = self._match_word("LEADING") or self._match_word("TRAILING")
                self.pos = save
                if not qualified:
                    return None

    def scan(self, warnings: list[str] | None = None) -> list[_ReplaceStatement]:
        """Return every well-formed REPLACE statement in the source. A
        ``REPLACE`` keyword that does not start a well-formed statement is
        reported on *warnings* (its substitutions would otherwise silently
        never happen) and otherwise left in place."""
        statements: list[_ReplaceStatement] = []
        while self.pos < self.length:
            ch = self.source[self.pos]
            # Skip over literals so a REPLACE inside a string is not matched.
            # A literal ends at the end of its line at the latest (this runs
            # after continuation records are merged): an unmatched quote
            # must not swallow the rest of the file (#251).
            if ch in _QUOTES:
                quote = ch
                self.pos += 1
                while self.pos < self.length:
                    if self.source[self.pos] in "\r\n":
                        break
                    if self.source[self.pos] == quote:
                        if (
                            self.pos + 1 < self.length
                            and self.source[self.pos + 1] == quote
                        ):
                            self.pos += 2
                            continue
                        self.pos += 1
                        break
                    self.pos += 1
                continue
            # A `*>` inline comment (outside a literal) runs to end of line:
            # a REPLACE mentioned there is prose, not a statement.
            if ch == "*" and self._peek(1) == ">":
                newline = self.source.find("\n", self.pos)
                self.pos = self.length if newline == -1 else newline
                continue
            keyword_start = self.pos
            # Left word-boundary check so ``NOREPLACE`` is not matched.
            prev = self.source[keyword_start - 1] if keyword_start > 0 else ""
            if (not (prev.isalnum() or prev in ("-", "_"))) and self._match_word(
                "REPLACE"
            ):
                # Captured immediately after the keyword match so a rewind
                # can't land mid-word when separators preceded the keyword
                # (keyword_start may point at those separators, or at a
                # `*>` comment the match skipped).
                after_keyword = self.pos
                stmt = self._parse_replace_at(after_keyword - len("REPLACE"))
                if stmt is not None:
                    statements.append(stmt)
                    continue
                # Not a well-formed REPLACE — rewind past the keyword only,
                # so the text _parse_replace_at consumed is re-scanned.
                if warnings is not None:
                    line = self.source.count("\n", 0, after_keyword) + 1
                    snippet = " ".join(
                        self.source[after_keyword - 7 : after_keyword + 50].split()
                    )
                    warnings.append(
                        f"Line {line}: REPLACE statement could not be parsed and "
                        f"was ignored -- its substitutions are NOT applied: "
                        f"{snippet!r}"
                    )
                self.pos = after_keyword
                continue
            self.pos += 1
        return statements


def _is_partial_operand(find_text: str, replace_text: str) -> bool:
    """A LEADING / TRAILING pair needs pseudo-text-1 to be exactly one
    non-literal text word, and pseudo-text-2 to be at most one."""
    find_words = [w[0] for w in _tokenize_text_words(find_text)]
    replace_words = [w[0] for w in _tokenize_text_words(replace_text)]
    return (
        len(find_words) == 1
        and not _is_literal_word(find_words[0])
        and len(replace_words) <= 1
    )


def _partial_replace(word: str, pair: _ReplacePair) -> str | None:
    """Return *word* rewritten by the partial-word *pair*, or ``None`` when the
    pair does not apply to it. A literal is never partially replaced."""
    pattern = pair.partial_word
    if pattern is None or _is_literal_word(word):
        return None
    upper = word.upper()
    if pair.mode == "LEADING":
        if not upper.startswith(pattern):
            return None
        return pair.replace_text + word[len(pattern) :]
    if pair.mode == "TRAILING":
        if not upper.endswith(pattern):
            return None
        return word[: len(word) - len(pattern)] + pair.replace_text
    # ``==:TAG:==``: every occurrence inside the word (``:P:-A-:P:``).
    hit = upper.find(pattern)
    if hit < 0:
        return None
    pieces: list[str] = []
    pos = 0
    while hit >= 0:
        pieces.append(word[pos:hit])
        pieces.append(pair.replace_text)
        pos = hit + len(pattern)
        hit = upper.find(pattern, pos)
    pieces.append(word[pos:])
    return "".join(pieces)


def _blank_span(text: str) -> str:
    """Return *text* with every non-newline character replaced by a space, so a
    removed span keeps its exact line (and column) footprint."""
    return "".join(c if c in "\r\n" else " " for c in text)


def _apply_pairs_to_segment(segment: str, pairs: list[_ReplacePair]) -> str:
    """Apply the active REPLACE *pairs* to *segment* via a single left-to-right
    text-word scan (first matching pair wins at each position). Non-matched text
    — including all whitespace and newlines — is preserved verbatim; a replaced
    span re-emits its newline count so the line total is unchanged."""
    active = [p for p in pairs if p.find_tokens or p.partial_word]
    if not active:
        return segment
    words = _tokenize_text_words(segment)
    out: list[str] = []
    pos = 0
    wi = 0
    n_words = len(words)
    while wi < n_words:
        matched: _ReplacePair | None = None
        partial_text: str | None = None
        for pair in active:
            if pair.partial_word is not None:
                partial_text = _partial_replace(words[wi][0], pair)
                if partial_text is None:
                    continue
                matched = pair
                break
            flen = len(pair.find_tokens)
            if wi + flen > n_words:
                continue
            if all(
                _word_eq(words[wi + k][0], pair.find_tokens[k]) for k in range(flen)
            ):
                matched = pair
                break
        if matched is None:
            wi += 1
            continue
        if partial_text is not None:
            start_char, end_char = words[wi][1], words[wi][2]
            out.append(segment[pos:start_char])
            out.append(partial_text)
            pos = end_char
            wi += 1
            continue
        flen = len(matched.find_tokens)
        start_char = words[wi][1]
        end_char = words[wi + flen - 1][2]
        out.append(segment[pos:start_char])
        span = segment[start_char:end_char]
        out.append(matched.replace_text + "\n" * span.count("\n"))
        pos = end_char
        wi += flen
    out.append(segment[pos:])
    return "".join(out)


def apply_replace_statements(source: str, warnings: list[str] | None = None) -> str:
    """Apply COBOL ``REPLACE`` compiler-directing statements to *source*.

    ``REPLACE ==a== BY ==b== [==c== BY ==d== ...] .`` establishes a set of
    pseudo-text substitutions applied to all following source text until the
    next ``REPLACE`` statement or ``REPLACE OFF.``. Matching is on the text-word
    stream (whitespace / comma / semicolon insensitive). The ``REPLACE``
    statements themselves are removed. Line count is preserved.

    Args:
        source: Free-form COBOL source (post ``normalize_fixed_format``).
        warnings: Optional list; receives a diagnostic if a ``REPLACE`` set is
            still active at end of input (no closing ``REPLACE OFF.``), and
            one per ``REPLACE`` keyword that is not a well-formed statement.

    Returns:
        Source with all REPLACE substitutions applied and the statements removed.
    """
    if "REPLACE" not in source.upper():
        return source

    statements = _ReplaceScanner(source).scan(warnings)
    if not statements:
        return source

    out: list[str] = []
    cursor = 0
    active: list[_ReplacePair] = []
    stack: list[list[_ReplacePair]] = []
    for stmt in statements:
        # Emit the segment before this REPLACE statement with the currently
        # active substitutions applied.
        segment = source[cursor : stmt.start]
        out.append(_apply_pairs_to_segment(segment, active))
        # Remove the REPLACE statement itself (preserving its newlines).
        out.append(_blank_span(source[stmt.start : stmt.end]))
        _update_replace_stack(stack, stmt)
        # The latest set is searched first.
        active = [pair for pairs in reversed(stack) for pair in pairs]
        cursor = stmt.end

    out.append(_apply_pairs_to_segment(source[cursor:], active))
    if active and warnings is not None:
        warnings.append(
            "REPLACE statement set was still active at end of source "
            "(no closing 'REPLACE OFF.'); substitutions applied through EOF"
        )
    return "".join(out)


def _update_replace_stack(
    stack: list[list[_ReplacePair]], stmt: _ReplaceStatement
) -> None:
    """Apply one REPLACE statement to the stack of active sets."""
    if stmt.is_off:
        if stmt.last:
            if stack:
                stack.pop()
        else:
            stack.clear()
    elif stmt.also:
        stack.append(list(stmt.pairs))
    else:
        stack[:] = [list(stmt.pairs)]


def find_replace_statement_spans(source: str) -> list[tuple[int, int]]:
    """``(start, end)`` offsets of every well-formed REPLACE statement in
    *source* (``REPLACE OFF.`` included), in source order."""
    return [(stmt.start, stmt.end) for stmt in _ReplaceScanner(source).scan()]


def strip_unexpanded_copy_statements(
    source: str,
    warnings: list[str] | None = None,
    omitted_lines: list[tuple[int, int]] | None = None,
) -> str:
    """Blank ``COPY`` statements that will not be expanded, preserving lines.

    In the standalone parse pipeline (``parse_cobol`` does not resolve
    copybooks) a ``COPY`` statement's text is not code the parser can use; worse,
    a ``COPY ... REPLACING ==pseudo-text==`` operand legally contains COBOL
    statement keywords and periods, which — left in the stream — are misparsed
    as malformed statements (e.g. ``BY MOVE`` leaking as a ``MOVE`` with no
    ``TO``). Removing the whole statement here mirrors what a compiler does when
    the copybook is unavailable: the text simply is not present.

    Reuses :class:`CopyStatementLexer` (the same pseudo-text-aware scanner the
    expansion path uses) so the statement span — including a REPLACING clause
    whose pseudo-text spans lines — is identified consistently.

    Args:
        source: Free-form COBOL source (post ``normalize_fixed_format``).
        warnings: Optional list; receives one diagnostic per removed COPY plus
            any diagnostics the lexer recorded for COPY statements it could not
            fully tokenize.
        omitted_lines: Optional list; receives the 1-based ``(first, last)``
            line range of each removed COPY, so a later pass can tell "nothing
            was written here" from "something was written here and dropped"
            (an EVALUATE's stacked-WHEN check relies on this).

    Returns:
        Source with recognized COPY statements blanked. When no COPY statements
        are present the input string is returned unchanged.
    """
    # A word-bounded search, so COPYRIGHT banners and names like COPY-COUNT
    # do not send every program through the lexer.
    if _COPY_WORD_RE.search(source) is None:
        return source

    lexer = CopyStatementLexer(source, "<main>")
    statements = lexer.tokenize_copy_statements()
    if not statements:
        if warnings is not None and lexer.warnings:
            warnings.extend(lexer.warnings)
        return source

    # Blank each statement span in place; iterate so we can splice by index.
    pieces: list[str] = []
    cursor = 0
    for stmt in sorted(statements, key=lambda s: s.start_index):
        start, end = stmt.start_index, stmt.end_index
        if start < cursor:
            continue
        pieces.append(source[cursor:start])
        pieces.append(_blank_span(source[start:end]))
        cursor = end
        if omitted_lines is not None:
            first = source.count("\n", 0, start) + 1
            omitted_lines.append((first, first + source.count("\n", start, end)))
        if warnings is not None:
            member = (stmt.member_name or "").strip()
            # Wording is path-neutral: this pass runs both when no copybook
            # path was configured AND when expansion ran but could not
            # resolve this member (missing file) — the caller can't tell
            # which from here.
            warnings.append(
                f"COPY {member} was not expanded; "
                "its content is omitted from the parsed program"
            )
    pieces.append(source[cursor:])
    if warnings is not None and lexer.warnings:
        warnings.extend(lexer.warnings)
    return "".join(pieces)


__all__ = [
    "apply_replace_statements",
    "find_replace_statement_spans",
    "strip_unexpanded_copy_statements",
]
