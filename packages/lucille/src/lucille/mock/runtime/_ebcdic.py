"""Shared EBCDIC codepage validation and collation tables (`lucille.mock.runtime`).

Single source of truth for Python EBCDIC codec validation, cached 256-byte
Latin-1 -> EBCDIC permutation tables (preserving X'00' LOW-VALUES and X'FF'
HIGH-VALUES at their endpoints), and verified GnuCOBOL 3.2 ``-febcdic-table=``
mappings.
"""

from __future__ import annotations

import codecs
import functools
from collections.abc import Mapping

DEFAULT_CODEPAGE = "cp037"

#: Verified GnuCOBOL 3.2 ``-febcdic-table=`` names for Python EBCDIC codecs.
#: ``default`` is GnuCOBOL's built-in US/CP037-compatible table;
#: ``ebcdic500_latin1`` ships in GnuCOBOL 3.2's ``COB_CONFIG_DIR``
#: (``ebcdic500_latin1.ttbl``). Any other validated EBCDIC codepage falls back
#: to ``default`` so ``cobc`` is never given an unknown table name.
GNUCOBOL_EBCDIC_TABLES: Mapping[str, str] = {
    "cp037": "default",
    "cp500": "ebcdic500_latin1",
}


def validate_codepage(codepage: str) -> str:
    """Validate *codepage* as a known Python EBCDIC codec and return its
    canonical name (e.g. ``'cp037'``, ``'cp500'``, ``'cp1140'``).

    Raises :class:`ValueError` for empty, unknown, or non-EBCDIC codecs
    (such as ``utf-8``, ``ascii``, ``latin-1``, ``cp1252``).
    """
    if not isinstance(codepage, str) or not codepage.strip():
        raise ValueError("codepage must be a non-empty string")
    raw = codepage.strip()
    try:
        info = codecs.lookup(raw)
    except LookupError as exc:
        raise ValueError(f"unknown EBCDIC codepage {codepage!r}") from exc
    if not getattr(info, "_is_text_encoding", True):
        raise ValueError(f"{codepage!r} is not an EBCDIC codepage")
    try:
        is_ebcdic = (
            b"\xc1\xc2\xc3".decode(info.name) == "ABC"
            and b"\xf0\xf1\xf2\xf3\xf4\xf5\xf6\xf7\xf8\xf9".decode(info.name)
            == "0123456789"
            and b"\x40".decode(info.name) == " "
        )
    except (UnicodeDecodeError, LookupError) as exc:
        raise ValueError(f"{codepage!r} is not an EBCDIC codepage") from exc
    if not is_ebcdic:
        raise ValueError(f"{codepage!r} is not an EBCDIC codepage")
    return info.name


@functools.lru_cache(maxsize=32)
def ebcdic_table(codepage: str = DEFAULT_CODEPAGE) -> bytes:
    """256-byte Latin-1 -> EBCDIC permutation table for *codepage*.

    ``X'00'`` (``LOW-VALUES``) stays ``0x00`` and ``X'FF'`` (``HIGH-VALUES``)
    stays ``0xFF`` (swapping ``0x9F``/``0xFF`` so Latin-1 ``U+00FF`` does not
    become ``0xDF``). Any Latin-1 byte unmapped in *codepage* (such as
    ``0xA4`` in ``cp1140``) receives an unused EBCDIC byte value in order so
    the table remains a strict 256-byte permutation.
    """
    canonical = validate_codepage(codepage)
    mapped: list[int | None] = [None] * 256
    used: set[int] = set()
    for byte in range(256):
        try:
            encoded = chr(byte).encode(canonical)
        except UnicodeEncodeError:
            continue
        if len(encoded) == 1:
            mapped[byte] = encoded[0]
            used.add(encoded[0])
    unused = iter(b for b in range(256) if b not in used)
    table = bytearray(v if v is not None else next(unused) for v in mapped)
    if table[0xFF] != 0xFF:
        ff_pos = table.index(0xFF)
        table[ff_pos], table[0xFF] = table[0xFF], table[ff_pos]
    return bytes(table)


def ebcdic_order(text: bytes, codepage: str = DEFAULT_CODEPAGE) -> bytes:
    """Translate *text* bytes into EBCDIC collation order for *codepage*."""
    return text.translate(ebcdic_table(codepage))


def gnucobol_ebcdic_table(codepage: str = DEFAULT_CODEPAGE) -> str:
    """Verified GnuCOBOL 3.2 ``-febcdic-table=`` argument for *codepage*."""
    canonical = validate_codepage(codepage)
    return GNUCOBOL_EBCDIC_TABLES.get(canonical, "default")


#: Default cp037 byte translation table (a permutation of all 256 bytes).
EBCDIC_TABLE: bytes = ebcdic_table(DEFAULT_CODEPAGE)
