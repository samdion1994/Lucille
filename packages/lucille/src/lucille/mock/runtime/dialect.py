"""Shop compiler dialect configuration (`[mock.dialect]` in ``lucille.toml``).

Maps IBM Enterprise COBOL compiler options (``TRUNC``, ``COLLATING``,
``SIGNS``, ``CODEPAGE``, ``ARITH``) to GnuCOBOL compile flags and identifies
which :mod:`lucille.mock.analysis.dialect_risk` findings are genuinely
neutralized by the active compiler configuration. The risks no option
neutralizes stay visible; of those, the ones `dialect_risk` marks as blocking
(``HEX_LITERAL``, ``INTERMEDIATE_PRECISION``, etc.) block L3, and the
informational ones (``NUMERIC_EDITED``, ``INTRINSIC``) do not.
"""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass
from typing import Any

TRUNC_VALUES = ("STD", "OPT", "BIN")
COLLATING_VALUES = ("EBCDIC", "ASCII")
SIGN_VALUES = ("mainframe", "native")
ARITH_VALUES = ("COMPAT", "EXTEND")

_KNOWN_DIALECT_KEYS = frozenset({"trunc", "collating", "signs", "codepage", "arith"})

#: Dialect risk codes that can NEVER be cleared by compiler flags alone.
UNNEUTRALIZABLE_RISK_CODES = frozenset(
    {
        "HEX_LITERAL",
        "INTERMEDIATE_PRECISION",
        "CLOCK_DEPENDENT",
        "NUMERIC_EDITED",
        "INTRINSIC",
    }
)


@dataclass(frozen=True)
class DialectConfig:
    """Validated ``[mock.dialect]`` table from ``lucille.toml``."""

    trunc: str = "STD"
    collating: str = "ASCII"
    signs: str = "native"
    codepage: str = "cp037"
    arith: str = "EXTEND"
    trunc_explicit: bool = False
    collating_explicit: bool = False
    signs_explicit: bool = False
    arith_explicit: bool = False

    @classmethod
    def from_mapping(cls, data: Mapping[str, Any]) -> DialectConfig:
        unknown = sorted(set(data) - _KNOWN_DIALECT_KEYS)
        if unknown:
            raise ValueError(
                f"unknown [mock.dialect] key(s): {', '.join(unknown)} "
                f"(recognized: {', '.join(sorted(_KNOWN_DIALECT_KEYS))})"
            )
        trunc = _enum_value(data, "trunc", TRUNC_VALUES, "STD", upper=True)
        collating = _enum_value(
            data, "collating", COLLATING_VALUES, "ASCII", upper=True
        )
        signs = _enum_value(data, "signs", SIGN_VALUES, "native", upper=False)
        arith = _enum_value(data, "arith", ARITH_VALUES, "EXTEND", upper=True)
        codepage_raw = data.get("codepage", "cp037")
        if not isinstance(codepage_raw, str) or not codepage_raw.strip():
            raise ValueError("[mock.dialect].codepage must be a non-empty string")
        return cls(
            trunc=trunc,
            collating=collating,
            signs=signs,
            codepage=codepage_raw.strip(),
            arith=arith,
            trunc_explicit="trunc" in data,
            collating_explicit="collating" in data,
            signs_explicit="signs" in data,
            arith_explicit="arith" in data,
        )

    def cobc_flags(self) -> tuple[str, ...]:
        """GnuCOBOL compile flags matching this shop dialect."""
        flags: list[str] = []
        if self.trunc_explicit:
            flags.append(
                "-fbinary-truncate" if self.trunc == "STD" else "-fno-binary-truncate"
            )
        if self.collating == "EBCDIC":
            # Two settings: the program's default collating sequence, and
            # the table that sequence is built from. The table alone leaves
            # comparisons in native (ASCII) order.
            flags.append("-fdefault-colseq=EBCDIC")
            flags.append("-febcdic-table=default")
        if self.signs == "mainframe":
            flags.append("-fsign=EBCDIC")
        if self.arith_explicit:
            flags.append(
                "-farithmetic-osvs"
                if self.arith == "COMPAT"
                else "-fno-arithmetic-osvs"
            )
        return tuple(flags)

    def neutralized_risk_codes(self) -> frozenset[str]:
        """Dialect risk codes genuinely neutralized by this configuration."""
        cleared: set[str] = set()
        if self.signs == "mainframe":
            cleared.add("SIGN_OVERPUNCH")
        if self.collating == "EBCDIC":
            cleared.update(
                {"EBCDIC_COLLATION", "SORT_COLLATION", "SEARCH_ALL_COLLATION"}
            )
        if self.trunc_explicit:
            cleared.add("BINARY_TRUNCATION")
        return frozenset(cleared - UNNEUTRALIZABLE_RISK_CODES)

    def to_dict(self) -> dict[str, Any]:
        return {
            "trunc": self.trunc,
            "collating": self.collating,
            "signs": self.signs,
            "codepage": self.codepage,
            "arith": self.arith,
            "cobcFlags": list(self.cobc_flags()),
            "neutralizedRisks": sorted(self.neutralized_risk_codes()),
        }


def _enum_value(
    data: Mapping[str, Any],
    key: str,
    allowed: tuple[str, ...],
    default: str,
    *,
    upper: bool,
) -> str:
    if key not in data:
        return default
    raw = data[key]
    if not isinstance(raw, str):
        raise ValueError(f"[mock.dialect].{key} must be a string")
    norm = raw.strip().upper() if upper else raw.strip().lower()
    if norm not in allowed:
        raise ValueError(
            f"[mock.dialect].{key} must be one of {', '.join(allowed)} (got {raw!r})"
        )
    return norm
