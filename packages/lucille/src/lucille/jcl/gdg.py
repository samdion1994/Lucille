"""Generation Data Group (GDG) name parsing and catalog definition model."""

from __future__ import annotations

import re
from typing import NamedTuple

_RE_RELATIVE = re.compile(r"^(?P<base>[^()]+)\((?P<sign>[+-]?)(?P<n>\d+)\)$")
_RE_ABSOLUTE = re.compile(r"^(?P<base>.+)\.(?P<gen>G\d{4}V\d{2})$")


class GdgReference(NamedTuple):
    """A generation of a GDG a dataset name codes."""

    #: GDG base name, upper case (e.g. ``"PROD.SALES.HIST"``).
    base: str
    #: Normalized generation: ``"+1"``, ``"0"``, ``"-1"`` (relative) or
    #: ``"G0001V00"`` (absolute).
    generation: str


class GdgDefinition(NamedTuple):
    """A GDG base definition parsed from IDCAMS ``DEFINE GDG`` or IEHPROGM ``BLDG``."""

    #: GDG base name, upper case.
    name: str
    #: Defining command (``"IDCAMS DEFINE GDG"`` or ``"IEHPROGM BLDG"``).
    command: str
    #: Maximum generations (``LIMIT(n)`` / ``ENTRIES=n``), or ``None`` when omitted.
    limit: int | None
    #: ``EMPTY`` coded (defaults ``False`` for both IDCAMS and IEHPROGM).
    empty: bool
    #: ``SCRATCH`` / IEHPROGM ``DELETE`` coded (defaults ``False``).
    scratch: bool


def gdg_reference(dsn: str) -> GdgReference | None:
    """The GDG generation *dsn* codes: ``X(+1)``, ``X(0)``, ``X(-1)`` (relative)
    or ``X.G0001V00`` (absolute); ``None`` for anything else (``X``,
    ``X(MEM)``, ``&&T``)."""
    clean = dsn.strip().upper()
    if not clean or clean.startswith("&&"):
        return None
    rel = _RE_RELATIVE.match(clean)
    if rel:
        base = rel.group("base").strip()
        if not base:
            return None
        number = int(rel.group("n"))
        sign = rel.group("sign")
        gen = "0" if number == 0 else f"{sign or '+'}{number}"
        return GdgReference(base, gen)
    abs_match = _RE_ABSOLUTE.match(clean)
    if abs_match:
        return GdgReference(abs_match.group("base"), abs_match.group("gen"))
    return None
