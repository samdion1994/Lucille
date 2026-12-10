"""Blank the comments inside EXEC SQL blocks before the lexer reads them.

The DB2 precompiler reads an EXEC SQL block character by character: a
``--`` comment runs to the end of the line, a ``/* ... */`` comment to its
closing ``*/``, and neither opens a string literal nor ends the block. The
COBOL lexer knows none of that: an apostrophe in ``/* don't touch */``
opened a literal that ran to the end of the line, hid the ``*/``, and the
whole statement up to END-EXEC was thrown away; an ``END-EXEC`` written in a
block comment ended the block early.

:func:`blank_sql_comments` replaces each such comment (delimiters included)
with blanks, so line and column numbers are unchanged. One exception keeps
the old ``--`` rule: an ``END-EXEC`` inside a comment stays the delimiter
when no later ``END-EXEC`` closes the block (a block whose only END-EXEC was
commented out is more likely a block whose comment never closed).
"""

from __future__ import annotations

import re

_WORD_CHARS = frozenset(
    "ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz0123456789-_"
)
_END_EXEC = re.compile(r"(?<![A-Za-z0-9_-])END-EXEC(?![A-Za-z0-9_-])", re.IGNORECASE)
_EXEC_SQL = re.compile(
    r"(?<![A-Za-z0-9_-])EXEC\s+SQL(?:IMS)?(?![A-Za-z0-9_-])", re.IGNORECASE
)
_EXEC_WORD = re.compile(r"(?<![A-Za-z0-9_-])EXEC(?![A-Za-z0-9_-])", re.IGNORECASE)


def blank_sql_comments(lines: list[str]) -> list[str]:
    """Return *lines* with the comments inside EXEC SQL blocks blanked."""
    if not any("EXEC" in line.upper() for line in lines):
        return lines
    text = "\n".join(lines)
    if not _EXEC_SQL.search(text):
        return lines
    return _Blanker(text).run().split("\n")


class _Blanker:
    def __init__(self, text: str) -> None:
        self.text = text
        self.out = list(text)

    def run(self) -> str:
        pos = 0
        while True:
            start = self._next_exec_sql(pos)
            if start is None:
                break
            pos = self._sql_block(start)
        return "".join(self.out)

    def _next_exec_sql(self, pos: int) -> int | None:
        """End offset of the next ``EXEC SQL`` outside a COBOL literal or
        ``*>`` comment."""
        text = self.text
        while True:
            match = _EXEC_SQL.search(text, pos)
            if match is None:
                return None
            if not self._in_cobol_literal_or_comment(match.start()):
                return match.end()
            pos = match.end()

    def _in_cobol_literal_or_comment(self, offset: int) -> bool:
        line_start = self.text.rfind("\n", 0, offset) + 1
        quote: str | None = None
        index = line_start
        while index < offset:
            char = self.text[index]
            if quote is not None:
                if char == quote:
                    quote = None
            elif char in "'\"":
                quote = char
            elif self.text.startswith("*>", index):
                return True
            index += 1
        return quote is not None

    def _sql_block(self, pos: int) -> int:
        """Blank the comments from *pos* to the block's END-EXEC; return the
        offset after it (or the end of the text)."""
        text = self.text
        length = len(text)
        while pos < length:
            char = text[pos]
            if char in "'\"":
                pos = self._skip_literal(pos, char)
            elif text.startswith("*>", pos):
                # a COBOL floating comment: the lexer skips the rest of the line
                pos = self._line_end(pos)
            elif text.startswith("--", pos) and not self._after_word(pos):
                pos = self._comment(pos, text.find("\n", pos), 0)
            elif text.startswith("/*", pos):
                close = text.find("*/", pos + 2)
                pos = self._comment(pos, close, 2)
            elif char in "Ee" and not self._after_word(pos):
                match = _END_EXEC.match(text, pos)
                if match is not None:
                    return match.end()
                pos += 1
            else:
                pos += 1
        return pos

    def _after_word(self, pos: int) -> bool:
        return pos > 0 and self.text[pos - 1] in _WORD_CHARS

    def _line_end(self, pos: int) -> int:
        end_of_line = self.text.find("\n", pos)
        return len(self.text) if end_of_line < 0 else end_of_line

    def _skip_literal(self, pos: int, quote: str) -> int:
        end_of_line = self._line_end(pos)
        close = self.text.find(quote, pos + 1, end_of_line)
        return end_of_line if close < 0 else close + 1

    def _comment(self, start: int, close: int, closer: int) -> int:
        """Blank the comment from *start* to *close* (+ *closer* characters);
        ``close < 0`` means it runs to the end of the text."""
        end = len(self.text) if close < 0 else close + closer
        inner = _END_EXEC.search(self.text, start, end)
        if inner is not None and not self._later_end_exec(end):
            end = inner.start()
        for index in range(start, end):
            if self.out[index] != "\n":
                self.out[index] = " "
        return end

    def _later_end_exec(self, pos: int) -> bool:
        """True when an END-EXEC follows *pos* before the next EXEC; words in
        SQL literals and comments do not count."""
        text = self.text
        length = len(text)
        while pos < length:
            char = text[pos]
            if char in "'\"":
                pos = self._skip_literal(pos, char)
            elif text.startswith("*>", pos) or (
                text.startswith("--", pos) and not self._after_word(pos)
            ):
                pos = self._line_end(pos)
            elif text.startswith("/*", pos):
                close = text.find("*/", pos + 2)
                pos = length if close < 0 else close + 2
            elif char in "Ee" and not self._after_word(pos):
                if _END_EXEC.match(text, pos):
                    return True
                if _EXEC_WORD.match(text, pos):
                    return False
                pos += 1
            else:
                pos += 1
        return False
