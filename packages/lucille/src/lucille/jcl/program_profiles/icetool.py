"""Profile for ``ICETOOL`` — the DFSORT batch toolkit.

Also matches ``SYNCTOOL``, Syncsort's ICETOOL-compatible batch toolkit,
which reads the same ``TOOLIN`` operator syntax.

ICETOOL reads a sequence of operator statements from ``TOOLIN`` (one
operator per logical statement), each naming its input/output DDs via
``FROM(ddname)`` / ``TO(ddname)`` / ``USING(xxxx)`` (the ``xxxxCNTL`` DD
holding its DFSORT statements, noted as ``USING(xxxxCNTL)``), plus the other
output DDs some write: ``SELECT ... DISCARD(dd)``, ``COUNT ... WRITE(dd)``,
``DISPLAY`` / ``OCCUR ... LIST(dd)``.  The DFSORT operators are ``COPY``,
``COUNT``, ``DATASORT``, ``DEFAULTS``, ``DISPLAY``, ``MERGE``, ``MODE``,
``OCCUR``, ``RANGE``, ``RESIZE``, ``SELECT``, ``SORT``, ``SPLICE``,
``STATS``, ``SUBSET``, ``UNIQUE`` and ``VERIFY``.

Like :mod:`lucille.jcl.program_profiles.sort`, this is a shallow parse: it
surfaces which operators ran and which DDs they touched without validating
field specifications.
"""

from __future__ import annotations

import re
from typing import TYPE_CHECKING

from ..utils import control_card_text, split_source_lines
from .base import (
    ProgramAnalysis,
    ProgramProfile,
    _concatenated_inline_data,
    _sysin_text,
)

if TYPE_CHECKING:
    from ..model import Step

_OPERATORS = (
    "COPY",
    "COUNT",
    "DATASORT",
    "DEFAULTS",
    "DISPLAY",
    "MERGE",
    "MODE",
    "OCCUR",
    "RANGE",
    "RESIZE",
    "SELECT",
    "SORT",
    "SPLICE",
    "STATS",
    "SUBSET",
    "UNIQUE",
    "VERIFY",
)
_RE_OPERATOR_LINE = re.compile(
    r"^\s*(" + "|".join(_OPERATORS) + r")\b(.*)$",
    re.IGNORECASE | re.MULTILINE,
)
# ``FROM(dd)`` / ``TO(dd)`` / ``TO(dd1,dd2,...)``: the group is the DD list.
_RE_FROM = re.compile(r"\bFROM\s*\(([A-Za-z0-9$#@,\s]+)\)", re.IGNORECASE)
_RE_TO = re.compile(r"\bTO\s*\(([A-Za-z0-9$#@,\s]+)\)", re.IGNORECASE)
# The other output DDs: SELECT's DISCARD, COUNT's WRITE, DISPLAY/OCCUR's LIST.
_OUTPUT_KEYWORDS = ("DISCARD", "WRITE", "LIST")
_RE_OUTPUTS = {
    keyword: re.compile(rf"\b{keyword}\s*\(([A-Za-z0-9$#@]+)\)", re.IGNORECASE)
    for keyword in _OUTPUT_KEYWORDS
}
# ``USING(xxxx)``: the operator's DFSORT statements are on DD ``xxxxCNTL``.
_RE_USING = re.compile(r"\bUSING\s*\(([A-Za-z0-9$#@]{1,4})\)", re.IGNORECASE)
# A quoted literal (``''`` is a quote inside it): HEADER('...'), TITLE('...').
_RE_LITERAL = re.compile(r"'(?:[^']|'')*'")
# A ``*`` in column 1 makes a comment statement.
_RE_COMMENT_LINE = re.compile(r"^\s*\*.*$")
# A continuation hyphen preceded by whitespace or ')' and followed by
# whitespace or end-of-line; anything after it on the same line is a remark.
_RE_CONTINUATION = re.compile(r"(?:^|(?<=[\s)]))-(?=\s|$)")


def _normalize_toolin(text: str) -> str:
    """Drop comment statements and join continued lines, so each is whole."""
    statements: list[str] = []
    current = ""
    for line in split_source_lines(text):
        body = line.rstrip()
        if not body.strip() or _RE_COMMENT_LINE.match(body):
            continue
        masked = _RE_LITERAL.sub(lambda m: " " * len(m.group(0)), body)
        hyphen = _RE_CONTINUATION.search(masked)
        if hyphen is not None:
            current += " " + body[: hyphen.start()]
            continue
        current += " " + body
        if current.strip():
            statements.append(current.strip())
        current = ""
    if current.strip():
        statements.append(current.strip())
    return "\n".join(statements)


def _dd_names(lists: list[str]) -> list[str]:
    """Flatten the matched ``(dd1,dd2,...)`` lists into DD names."""
    return [
        name.strip() for group in lists for name in group.split(",") if name.strip()
    ]


def _toolin_text(step: Step) -> str:
    data = _concatenated_inline_data(step, "TOOLIN")
    if data:
        return control_card_text(data)
    # Some jobs route TOOLIN through SYSIN instead.
    return _sysin_text(step) or ""


class ICETOOLProfile(ProgramProfile):
    program_names = frozenset({"ICETOOL", "SYNCTOOL"})

    def analyze(self, step: Step) -> ProgramAnalysis:
        text = _toolin_text(step)
        notes: list[str] = []

        for m in _RE_OPERATOR_LINE.finditer(_normalize_toolin(text)):
            operator = m.group(1).upper()
            # Report text such as HEADER('ACCOUNT TO(X)') names no DD (#220).
            tail = _RE_LITERAL.sub("''", m.group(2))
            froms = _dd_names(_RE_FROM.findall(tail))
            tos = _dd_names(_RE_TO.findall(tail))
            parts = []
            if froms:
                parts.append(f"FROM({','.join(froms)})")
            if tos:
                parts.append(f"TO({','.join(tos)})")
            usings = [f"{name.upper()}CNTL" for name in _RE_USING.findall(tail)]
            if usings:
                parts.append(f"USING({','.join(usings)})")
            for keyword, pattern in _RE_OUTPUTS.items():
                outputs = _dd_names(pattern.findall(tail))
                if outputs:
                    parts.append(f"{keyword}({','.join(outputs)})")
            detail = f" {' '.join(parts)}" if parts else ""
            notes.append(f"{operator}{detail}")

        program = step.program or "ICETOOL"
        summary = (
            f"{program}: {len(notes)} operator(s)"
            if notes
            else f"{program} with no recognised TOOLIN operators"
        )
        return ProgramAnalysis(
            program=program,
            step_name=step.name or "",
            summary=summary,
            dataset_events=[],
            notes=notes,
            raw_control=text or None,
        )
