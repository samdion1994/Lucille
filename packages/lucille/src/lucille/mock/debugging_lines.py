"""Fixed-format debugging lines (`D` in column 7) under `SOURCE-COMPUTER
... WITH DEBUGGING MODE` (issue #274).

The compiler compiles a D line as ordinary code when the program declares
WITH DEBUGGING MODE, and as a comment otherwise. lucille.cobol and
`normalize_fixed_format` treat every D line as a comment by default, so
such a program lost its D lines twice: the AST (and its boundary sites)
never saw them, and neither did the text the splicer hands to cobc.
`activate_debugging_lines` makes the source say what the compiler reads:
the D indicator becomes a space, so the parser, the reachability gate and
the compiled sandbox all agree. Line numbers and columns do not move.
"""

from __future__ import annotations

import re

from lucille.cobol.api import (
    code_area,
    indicator,
    is_fixed_comment_line,
    is_fixed_debug_line,
)

_DEBUG_INDICATOR_RE = re.compile(r"(?m)^([^\r\n]{6})[dD]")
_LINE_RE = re.compile(r"[^\r\n]+")
_LITERAL_RE = re.compile(r"'[^']*'?|\"[^\"]*\"?")
#: The SOURCE-COMPUTER paragraph's entry: everything up to its ending period.
_SOURCE_COMPUTER_RE = re.compile(
    r"(?<![\w-])SOURCE-COMPUTER\s*\.(.*?)\.(?:\s|$)", re.IGNORECASE | re.DOTALL
)
_DEBUGGING_MODE_RE = re.compile(r"(?<![\w-])DEBUGGING\s+MODE(?![\w-])", re.IGNORECASE)


def _code_text(source: str) -> str:
    """Columns 8-72 of every code line of fixed-format `source`, literals
    blanked: no comment line, no D line, no sequence or identification area."""
    out: list[str] = []
    for match in _LINE_RE.finditer(source):
        line = match.group()
        if (
            not indicator(line)
            or is_fixed_comment_line(line)
            or is_fixed_debug_line(line)
        ):
            continue
        out.append(_LITERAL_RE.sub(" ", code_area(line)))
    return "\n".join(out)


def declares_debugging_mode(source: str) -> bool:
    """Whether fixed-format `source`'s SOURCE-COMPUTER paragraph says [WITH]
    DEBUGGING MODE, across line breaks (#497). The phrase in a literal, a D
    line, a comment or columns 73-80, or anywhere outside that paragraph,
    does not count."""
    text = _code_text(source)
    return any(
        _DEBUGGING_MODE_RE.search(m.group(1))
        for m in _SOURCE_COMPUTER_RE.finditer(text)
    )


def activate_debugging_lines(source: str) -> str:
    """`source` with every D line turned into a code line when it declares
    WITH DEBUGGING MODE; unchanged otherwise."""
    if not declares_debugging_mode(source):
        return source
    return _DEBUG_INDICATOR_RE.sub(r"\1 ", source)
