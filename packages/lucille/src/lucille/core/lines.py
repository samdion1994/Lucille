"""Record-boundary line splitting.

``str.splitlines()`` breaks on every Unicode line boundary: not only ``\\n``,
``\\r\\n`` and ``\\r`` but also form feed (``\\x0c``, a page eject inside a
comment), vertical tab, NEL (``\\x85``, which EBCDIC x'15' becomes after a
cp037 decode, and a cp1252 ``…`` decoded as latin-1), U+2028/2029 and the
``\\x1c``-``\\x1e`` separators. A physical record holding one of those became
two lines, and every line number after it was off by one against the editor
and the listing. A record is delimited by ``\\n``, ``\\r\\n`` or ``\\r`` and
nothing else.
"""

from __future__ import annotations

import re

__all__ = ["blank_jcl_records", "split_source_lines"]

_LINE_BREAK_RE = re.compile(r"\r\n|\r|\n")
_LINE_WITH_END_RE = re.compile(r"[^\r\n]*(?:\r\n|\r|\n)|[^\r\n]+")


def split_source_lines(text: str, keepends: bool = False) -> list[str]:
    """Split *text* into lines on ``\\n`` / ``\\r\\n`` / ``\\r`` only.

    Mirrors ``str.splitlines(keepends)`` otherwise: no trailing empty line for
    a terminating line break, ``[]`` for ``""``.
    """
    if not text:
        return []
    if keepends:
        return _LINE_WITH_END_RE.findall(text)
    if "\r" not in text:
        # The common case (decoded sources are LF-normalized): the C
        # splitter, not the regex engine, over the whole text.
        parts = text.split("\n")
    else:
        parts = _LINE_BREAK_RE.split(text)
    if parts[-1] == "":
        parts.pop()
    return parts


def blank_jcl_records(text: str) -> str:
    """*text* with its JCL records (``//``, ``/*``) blanked; line numbers stay.

    Every other record stays, the in-stream data of every step included (and
    a ``DLM=`` delimiter line): a caller that needs one step's SYSIN must cut
    it out itself.
    """
    return "\n".join(
        "" if line.startswith(("//", "/*")) else line
        for line in split_source_lines(text)
    )
