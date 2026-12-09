"""The DDs a utility step writes whatever their ``DISP`` says.

An existing dataset (a VSAM cluster, a preallocated file) is coded ``SHR``
or ``OLD`` and still loaded by a sort's ``SORTOUT`` or ``OUTFIL``, by
IEBGENER's ``SYSUT2`` or by an IDCAMS ``REPRO OUTFILE(dd)``. DISP alone
reads those DDs as reads; the JCL lineage and the scan ask this first.
"""

from __future__ import annotations

import re
from typing import Any

#: Program names of the sorts and of the copy utilities.
SORT_PROGRAMS = frozenset({"SORT", "DFSORT", "ICEMAN", "SORTD", "SYNCSORT"})
COPY_PROGRAMS = frozenset({"IEBGENER", "ICEGENER", "IEBUPDTE"})
TOOL_PROGRAMS = frozenset({"ICETOOL", "SYNCTOOL"})

#: IEBCOPY ``COPY OUTDD=dd`` (``O=dd``), ``COPYMOD`` too.
_IEBCOPY_OUT = re.compile(r"\b(?:OUTDD|O)\s*=\s*\(?\s*([A-Z@#$][A-Z0-9@#$]{0,7})", re.I)
#: ICETOOL / SYNCTOOL ``TO(dd[,dd...])``.
_TOOL_TO = re.compile(r"\bTO\s*\(([^)]*)\)", re.I)
#: ADRDSSU ``OUTDDNAME(dd[,dd])`` / ``OUTDD(dd)`` / ``ODD(dd)``.
_DSS_OUT = re.compile(r"\b(?:OUTDDNAME|OUTDD|ODD)\s*\(([^)]*)\)", re.I)
_DDNAME = re.compile(r"[A-Z@#$][A-Z0-9@#$]{0,7}", re.I)
#: A quoted literal (``HEADER('TO(X)')``): report text, never a DD name.
_LITERAL = re.compile(r"'(?:[^']|'')*'|\"[^\"]*\"")
#: A comment statement: ``*`` in column 1 (ICETOOL, IEBCOPY, ADRDSSU) or a
#: ``/* ... */`` comment (ADRDSSU).
_COMMENT = re.compile(r"^\*[^\n]*$|/\*.*?\*/", re.M | re.S)
#: Both, in one pass: whichever starts first wins, so ``'/*'`` in a literal
#: opens no comment and a quote inside a comment opens no literal.
_LITERAL_OR_COMMENT = re.compile(
    f"(?P<literal>{_LITERAL.pattern})|(?:{_COMMENT.pattern})", re.M | re.S
)


def _blank_literals_and_comments(text: str) -> str:
    return _LITERAL_OR_COMMENT.sub(
        lambda m: "''" if m.group("literal") is not None else "", text
    )


def _named_dds(step: Any, dd: str, patterns: tuple[re.Pattern[str], ...]) -> set[str]:
    """The DD names *patterns* find in the in-stream data of *step*'s *dd*."""
    from .program_profiles.base import _concatenated_inline_data

    text = _concatenated_inline_data(step, dd) or ""
    text = _blank_literals_and_comments(text)
    found: set[str] = set()
    for pattern in patterns:
        for match in pattern.finditer(text):
            found.update(n.upper() for n in _DDNAME.findall(match.group(1)))
    return found


def utility_output_dds(step: Any) -> dict[str, str]:
    """DD name -> what writes it, for the DDs the utility *step* runs writes
    by its own rules: a sort's ``SORTOUT``, ``SORTOFnn`` and ``OUTFIL
    FNAMES=`` DDs, IEBGENER's and IEBUPDTE's ``SYSUT2``, IEBCOPY's
    ``OUTDD=``, ICETOOL's and SYNCTOOL's ``TO()``, ADRDSSU's
    ``OUTDDNAME()``, the DD an IDCAMS ``REPRO OUTFILE(dd)`` names. Empty for a program that is none of these."""
    from .program_profiles.idcams import idcams_command_uses
    from .program_profiles.sort import sort_output_ddnames

    program = (getattr(step, "program", None) or "").strip().upper()
    names = [(dd.name or "").upper() for dd in step.dd_statements]
    if program in SORT_PROGRAMS:
        outputs = sort_output_ddnames(step)
        return {n: program for n in names if n and n in outputs}
    if program in COPY_PROGRAMS:
        return {n: program for n in names if n == "SYSUT2"}
    if program == "IEBCOPY":
        outputs = _named_dds(step, "SYSIN", (_IEBCOPY_OUT,))
        return {n: program for n in names if n and n in outputs}
    if program in TOOL_PROGRAMS:
        outputs = _named_dds(step, "TOOLIN", (_TOOL_TO,))
        return {n: program for n in names if n and n in outputs}
    if program == "ADRDSSU":
        outputs = _named_dds(step, "SYSIN", (_DSS_OUT,))
        return {n: program for n in names if n and n in outputs}
    if program == "IDCAMS":
        return {
            dd.upper(): f"IDCAMS {command}"
            for role, _, dd, command in idcams_command_uses(step)
            if role == "write" and dd.upper() != "SYSIN"
        }
    return {}
