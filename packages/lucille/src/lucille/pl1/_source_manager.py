"""Source-manager include directives: CA Librarian ``++INCLUDE`` and
CA Panvalet ``-INC``.

The source manager expands these before the compiler runs, so they are not
PL/I and the lexer must never see them (``-INC X`` would lex as an expression
glued onto the next statement). They are recognised record by record, before
margins are applied (column 1, where they usually start, holds ``+`` / ``-``,
which the margin step would blank as carriage control), and blanked out.
"""

import re

from ._margins import Margins, detect_margins
from .models.ast_base import SourceLocation
from .models.statements.misc import IncludeDirective

_DIRECTIVE = re.compile(
    r"^\s*(?P<verb>\+\+INCLUDE|-INC)\s+(?P<member>[A-Z@#$][A-Z0-9@#$_-]*)\s*$",
    re.IGNORECASE,
)

_KINDS = {"++INCLUDE": "librarian", "-INC": "panvalet"}


def extract_source_manager_includes(
    source: str, margins: Margins, *, keep_raw: bool = True
) -> tuple[str, list[IncludeDirective]]:
    """Return *source* with every ``++INCLUDE`` / ``-INC`` record blanked,
    and one :class:`IncludeDirective` (``kind`` librarian / panvalet) each.

    Blanking keeps every record's length, so offsets, lines and columns of
    the rest of the source are unchanged. With margins in effect the
    sequence field (past the right margin) is not part of the directive.
    """
    resolved = detect_margins(source) if margins == "auto" else margins
    right = resolved[1] if isinstance(resolved, tuple) else None
    records = source.split("\n")
    includes: list[IncludeDirective] = []
    for number, record in enumerate(records, start=1):
        if "INC" not in record.upper():
            continue
        body = record.rstrip("\r")
        text = body[:right] if right is not None else body
        match = _DIRECTIVE.match(text)
        if not match:
            continue
        verb = match.group("verb").upper()
        includes.append(
            IncludeDirective(
                SourceLocation(number, match.start("verb") + 1),
                member_name=match.group("member").upper(),
                raw_statement=text.strip() if keep_raw else "",
                kind=_KINDS[verb],
            )
        )
        records[number - 1] = " " * len(body) + record[len(body) :]
    return "\n".join(records), includes
